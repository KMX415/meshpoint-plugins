"""LoRa spectrum service: rtl_power sweep -> waterfall rows, bursts, history.

Lifecycle: the plugin runtime calls ``start()``/``stop()`` for the service itself and
they never touch hardware. The dongle is only opened by ``begin_capture()``, which the
admin-only /start route calls, and which claims the shared SDR reservation first
(see ``src/audio/sdr_registry.py``). Only one RTL-SDR plugin can run at a time.

Pipeline:  rtl_power -f lo:hi:bin -i interval -c 20% -  (CSV on stdout)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import signal
import time
from collections import deque
from pathlib import Path
from typing import Optional

from src.audio import sdr_registry

from .bands import band_for, band_list
from .history import ChannelHistory
from .settings import SpectrumSettings, build_settings
from .sweep import BurstDetector, SweepAssembler, downsample_max, parse_rtl_power_line

logger = logging.getLogger(__name__)

_OWNER = "lora-spectrum"
_MAX_ROWS = 200
_MAX_EVENTS = 200
_WATERFALL_COLUMNS = 512
_START_RETRIES = 3
_DEVICE_SETTLE_SECS = 0.4
_START_CHECK_SECS = 0.6
_SAVE_EVERY_SECS = 30.0
_ERROR_RE = re.compile(r"failed|error|cannot|could not|invalid|no supported|usb_", re.IGNORECASE)


class SpectrumService:
    def __init__(self, config: dict, region: str, database_path=None) -> None:
        base = SpectrumSettings()
        self.default_settings = build_settings(
            base, {"region": config.get("region") or region, **{
                k: config.get(k) for k in ("interval_s", "gain_db", "bin_khz", "threshold_db")
            }},
        )
        self.settings = self.default_settings
        self._history_path: Optional[Path] = None
        if database_path:
            self._history_path = Path(database_path).resolve().parent / "lora-spectrum" / "history.json"
        self.history = ChannelHistory()
        self._load_history()
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._tasks: list = []
        self._lock = asyncio.Lock()
        self._last_error = ""
        self._seq = 0
        self._sweeps = 0
        self._noise_floor: Optional[float] = None
        self._last_sweep_at = 0.0
        self._last_save = 0.0
        self._dirty = False
        self.rows: "deque[dict]" = deque(maxlen=_MAX_ROWS)
        self.events: "deque[dict]" = deque(maxlen=_MAX_EVENTS)
        self._assembler: Optional[SweepAssembler] = None
        self._detector: Optional[BurstDetector] = None

    # -- plugin runtime lifecycle (no hardware) -------------------------------

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        await self.end_capture()
        self._save_history(force=True)

    # -- capture control ------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def begin_capture(self, **overrides) -> None:
        """Raises ValueError for bad settings, RuntimeError if rtl_power is missing,
        the dongle is claimed elsewhere, or the receiver will not start."""
        if shutil.which("rtl_power") is None:
            raise RuntimeError("rtl_power not found on PATH (install the rtl-sdr package)")
        async with self._lock:
            if self.running:
                return
            self.settings = build_settings(self.default_settings, overrides)
            band = band_for(self.settings.region)
            bin_hz = self.settings.bin_khz * 1000.0
            self._assembler = SweepAssembler(band["lo_hz"], band["hi_hz"], bin_hz)
            self._detector = BurstDetector(
                self._assembler.n_bins, bin_hz, band["lo_hz"], threshold_db=self.settings.threshold_db,
            )
            sdr_registry.claim(_OWNER)
            try:
                await self._start_retrying(band, bin_hz)
            except Exception:
                sdr_registry.release(_OWNER)
                raise

    async def end_capture(self) -> None:
        async with self._lock:
            await self._stop_locked()

    def clear(self) -> None:
        self.rows.clear()
        self.events.clear()
        self.history.clear()
        self._dirty = True
        self._save_history(force=True)

    # -- data views -----------------------------------------------------------

    def status(self) -> dict:
        band = band_for(self.settings.region)
        return {
            "running": self.running,
            "settings": self.settings.as_dict(),
            "band": {"lo_hz": band["lo_hz"], "hi_hz": band["hi_hz"], "name": band["name"]},
            "columns": min(_WATERFALL_COLUMNS, self._assembler.n_bins if self._assembler else _WATERFALL_COLUMNS),
            "noise_floor_db": self._noise_floor,
            "sweeps": self._sweeps,
            "last_sweep_at": self._last_sweep_at,
            "seq": self._seq,
            "last_error": self._last_error,
            "owner": sdr_registry.current_owner(),
        }

    def waterfall(self, since: int = 0) -> dict:
        rows = [r for r in self.rows if r["seq"] > since]
        return {"seq": self._seq, "rows": rows, **{k: v for k, v in self.status().items()
                                                   if k in ("band", "columns", "noise_floor_db", "running")}}

    def recent_events(self, limit: int = 100) -> list:
        return list(self.events)[-limit:][::-1]

    def history_list(self) -> list:
        return self.history.as_list()

    @staticmethod
    def bands() -> list:
        return band_list()

    # -- internals ------------------------------------------------------------

    async def _start_retrying(self, band, bin_hz) -> None:
        cmd = ["rtl_power", "-f", "%d:%d:%d" % (band["lo_hz"], band["hi_hz"], bin_hz),
               "-i", "%g" % self.settings.interval_s, "-c", "20%"]
        if self.settings.gain_db > 0:
            cmd += ["-g", "%g" % self.settings.gain_db]
        cmd.append("-")
        last = ""
        for attempt in range(_START_RETRIES):
            self._last_error = ""
            self._proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            stderr_task = asyncio.create_task(self._read_stderr(self._proc))
            await asyncio.sleep(_START_CHECK_SECS)
            if self._proc.returncode is None:
                self._tasks = [asyncio.create_task(self._read_stdout(self._proc)), stderr_task]
                return
            await asyncio.gather(stderr_task, return_exceptions=True)
            last = self._last_error or "rtl_power exited with code %s" % self._proc.returncode
            self._proc = None
            await asyncio.sleep(_DEVICE_SETTLE_SECS)
        raise RuntimeError(last)

    async def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
                await proc.wait()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        sdr_registry.release(_OWNER)
        self._save_history(force=True)

    async def _read_stdout(self, proc) -> None:
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                self._handle_line(raw.decode("utf-8", "replace"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("lora-spectrum reader failed")
        await proc.wait()
        if self._proc is proc:
            self._last_error = self._last_error or "rtl_power stopped unexpectedly"
            self._proc = None
            sdr_registry.release(_OWNER)
            self._save_history(force=True)

    async def _read_stderr(self, proc) -> None:
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").strip()
                if _ERROR_RE.search(text):
                    self._last_error = text[:200]
        except asyncio.CancelledError:
            raise

    def _handle_line(self, line: str) -> None:
        hop = parse_rtl_power_line(line)
        if hop is None or self._assembler is None or self._detector is None:
            return
        row = self._assembler.add(hop)
        if row is None:
            return
        now = time.time()
        emissions, floor = self._detector.process(row)
        self._seq += 1
        self._sweeps += 1
        self._noise_floor = round(floor, 1)
        self._last_sweep_at = now
        self.rows.append({"seq": self._seq, "t": now, "v": downsample_max(row, _WATERFALL_COLUMNS)})
        region = self.settings.region
        for em in emissions:
            if not em.new:
                continue
            self.events.append({
                "t": now, "region": region, "freq_hz": int(em.center_hz), "width_hz": int(em.width_hz),
                "peak_db": round(em.peak_db, 1), "snr_db": round(em.snr_db, 1), "protocol": "unknown",
            })
            self.history.record(region, em.center_hz, em.width_hz, em.peak_db, now)
            self._dirty = True
        self._save_history()

    def _load_history(self) -> None:
        if self._history_path is None:
            return
        try:
            self.history.loads(self._history_path.read_text("utf-8"))
        except OSError:
            pass

    def _save_history(self, force: bool = False) -> None:
        if self._history_path is None or not self._dirty:
            return
        now = time.monotonic()
        if not force and now - self._last_save < _SAVE_EVERY_SECS:
            return
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._history_path.with_suffix(".tmp")
            tmp.write_text(self.history.dumps(), "utf-8")
            tmp.replace(self._history_path)
            self._dirty = False
            self._last_save = now
        except OSError:
            logger.warning("lora-spectrum could not save its history")
