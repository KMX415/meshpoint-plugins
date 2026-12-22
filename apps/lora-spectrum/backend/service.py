"""LoRa spectrum service: rtl_power sweep -> waterfall rows, bursts, history.

Lifecycle: the plugin runtime calls ``start()``/``stop()`` for the service itself and
they never touch hardware. The dongle is only opened by ``begin_capture()``, which the
admin-only /start route calls, and which claims the shared SDR reservation first
(see ``src/audio/sdr_registry.py``). Only one RTL-SDR plugin can run at a time.

Pipeline:  rtl_power -f lo:hi:bin -i interval -c 20% -  (CSV on stdout)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Optional

from src.audio import sdr_registry

from .bands import band_for, band_list
from .correlate import BurstObs, Correlator, PacketObs
from .history import ChannelHistory
from .protocol import LABELS, classify as classify_channel, plan_groups, survey_slots
from .settings import SpectrumSettings, build_settings
from .survey import (
    SurveyAccumulator, SurveyStore, build_meta, build_report, is_valid_id, make_id, report_csv, summarize,
    validate_duration,
)
from .sweep import BurstDetector, SweepAssembler, downsample_max, parse_rtl_power_line

logger = logging.getLogger(__name__)

_OWNER = "lora-spectrum"
_MAX_ROWS = 200
_MAX_EVENTS = 200
_WATERFALL_COLUMNS = 512
_START_RETRIES = 3
_DEVICE_SETTLE_SECS = 0.4
_START_CHECK_SECS = 0.6
_TERM_GRACE_SECS = 3.0
_SAVE_EVERY_SECS = 30.0
_CALIBRATION_WARMUP_SWEEPS = 3
_MAX_PENDING_PACKETS = 500
_CAL_LOG_MIN_GAP_SECS = 30.0
_CAL_LOG_SUMMARY_SECS = 300.0
_CAL_LOG_PPM_STEP = 0.5
_MATCH_LOG_MAX_BYTES = 3_000_000
_CAL_SPAN_HZ = 1_800_000.0      # one rtl_power hop, centred on the concentrator channel
_CAL_MIN_SNR_DB = 25.0          # only strong bursts have trustworthy edges
_CAL_MAX_OFFSET_FRACTION = 0.4  # burst centre must be within this fraction of the bandwidth
_CAL_WIDTH_RATIO = (0.5, 1.3)   # -10 dB width / channel bandwidth
_ERROR_RE = re.compile(r"failed|error|cannot|could not|invalid|no supported|usb_", re.IGNORECASE)
_PPM_SET_RE = re.compile(r"^Tuner error set to -?\d+ ppm\.$")   # rtl_power confirming -p, not a failure


def _optional_float(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _protocol_name(value) -> Optional[str]:
    """The concentrator's protocol for a packet as a lower-case name ("meshtastic"), or None."""
    name = getattr(value, "value", value)
    return name.lower() if isinstance(name, str) else None


async def _finish(cleanup) -> None:
    """Run the *cleanup* coroutine to its end, even if the calling task is cancelled again meanwhile."""
    task = asyncio.ensure_future(cleanup)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if not task.cancelled() and task.exception() is not None:
        logger.error("lora-spectrum cleanup failed", exc_info=task.exception())


class SpectrumService:
    def __init__(self, config: dict, region: str, database_path=None, radio=None) -> None:
        base = SpectrumSettings()
        self.default_settings = build_settings(
            base, {"region": config.get("region") or region, **{
                k: config.get(k) for k in ("interval_s", "gain_db", "bin_khz", "threshold_db", "ppm")
            }},
        )
        self.settings = self.default_settings
        self._radio = radio          # (frequency_hz, bandwidth_hz) of the concentrator channel, or None
        self._mode = "sweep"
        self._active_band: Optional[dict] = None
        self._history_path: Optional[Path] = None
        self._match_log_path: Optional[Path] = None
        self._survey_store: Optional[SurveyStore] = None
        if database_path:
            self._history_path = Path(database_path).resolve().parent / "lora-spectrum" / "history.json"
            self._match_log_path = self._history_path.with_name("matches.jsonl")
            self._survey_store = SurveyStore(self._history_path.with_name("surveys"))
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
        self.correlator = Correlator()
        self._pending_packets: "deque[PacketObs]" = deque(maxlen=_MAX_PENDING_PACKETS)
        self._pipeline_attached = False
        self._survey: Optional[SurveyAccumulator] = None
        self._survey_info: Optional[dict] = None
        self._survey_timer: Optional[asyncio.Task] = None
        self._last_report: Optional[dict] = None
        self._cal_logged_ppm: Optional[float] = None
        self._cal_logged_at = 0.0
        self._cal_logged_settled = 0

    # -- plugin runtime lifecycle (no hardware) -------------------------------

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        await self.end_capture()
        self._save_history(force=True)

    def attach_pipeline(self, pipeline) -> None:
        """Listen to the concentrator's decoded packets for correlation.

        The core has no way to remove a packet callback, so register once and let the callback
        ignore packets whenever the sweep is not running.
        """
        if self._pipeline_attached or pipeline is None or not hasattr(pipeline, "on_packet"):
            return
        pipeline.on_packet(self._on_packet)
        self._pipeline_attached = True

    def _on_packet(self, packet) -> None:
        # May run on another thread than the event loop: only queue here; _handle_line drains it.
        meta = getattr(packet, "signal", None)
        if meta is None or not self.running:
            return
        try:
            self._pending_packets.append(PacketObs(
                t=time.time(), freq_hz=float(meta.frequency_mhz) * 1e6,
                bw_hz=float(meta.bandwidth_khz) * 1e3, rssi=meta.rssi, snr=meta.snr,
                sf=int(meta.spreading_factor),
                freq_offset_hz=_optional_float(getattr(meta, "frequency_offset_hz", None)),
                protocol=_protocol_name(getattr(packet, "protocol", None)),
            ))
        except (TypeError, ValueError):
            return

    # -- capture control ------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def begin_capture(self, mode=None, duration_min=None, label=None, location=None, antenna=None,
                            notes=None, **overrides) -> None:
        """Raises ValueError for bad settings, RuntimeError if rtl_power is missing,
        the dongle is claimed elsewhere, or the receiver will not start. A failed or cancelled start
        ends rtl_power and releases the dongle before the error or the cancellation propagates.

        ``mode`` is ``"sweep"`` (the whole region band, hopping) or ``"calibrate"`` (one hop parked
        on the concentrator's channel, to measure the dongle's frequency error), or ``"survey"`` (a sweep
        that also tallies per-channel occupancy into a report; ``duration_min`` ends it automatically,
        ``None`` runs until stopped)."""
        mode = mode or "sweep"
        if mode not in ("sweep", "calibrate", "survey"):
            raise ValueError("mode must be sweep, calibrate or survey")
        duration_min = validate_duration(duration_min) if mode == "survey" else None
        meta = build_meta(label=label, location=location, antenna=antenna, notes=notes)
        if mode == "calibrate" and self._radio is None:
            raise ValueError("The concentrator channel is not known, so calibrate mode is unavailable")
        if shutil.which("rtl_power") is None:
            raise RuntimeError("rtl_power not found on PATH (install the rtl-sdr package)")
        async with self._lock:
            if self.running:
                return
            self.settings = build_settings(self.default_settings, overrides)
            self.correlator.time_tol_s = max(4.0, 3.0 * self.settings.interval_s)
            self.correlator.settle_s = self.correlator.time_tol_s + 1.0
            self._pending_packets.clear()
            if mode == "calibrate":
                centre, _bandwidth = self._radio
                band = {"lo_hz": centre - _CAL_SPAN_HZ / 2, "hi_hz": centre + _CAL_SPAN_HZ / 2,
                        "name": "Calibration %.3f MHz" % (centre / 1e6)}
                bin_hz = 10_000.0
                self.settings = replace(self.settings, interval_s=1.0)    # rtl_power rounds to whole seconds
                # rtl_power picks its own bin size; the detector grid is built from the first line.
                self._assembler = None
                self._detector = None
            else:
                band = band_for(self.settings.region)
                bin_hz = self.settings.bin_khz * 1000.0
                self._assembler = SweepAssembler(band["lo_hz"], band["hi_hz"], bin_hz)
                self._detector = BurstDetector(
                    self._assembler.n_bins, bin_hz, band["lo_hz"], threshold_db=self.settings.threshold_db,
                )
            self._survey = self._survey_info = None
            if mode == "survey":
                started = time.time()
                self._survey = SurveyAccumulator(
                    band["lo_hz"], bin_hz, self._assembler.n_bins, self.settings.threshold_db,
                    slots=survey_slots(self.settings.region), groups=plan_groups(self.settings.region))
                self._survey_info = {
                    "id": make_id(started), "meta": meta, "region": self.settings.region, "band": dict(band),
                    "settings": self.settings.as_dict(), "started_at": started,
                    "requested_s": None if duration_min is None else duration_min * 60.0,
                }
            if mode != self._mode:
                self.reset_calibration()
            self._mode = mode
            self._active_band = dict(band)
            self.correlator.ppm_from_matches = mode != "calibrate"
            sdr_registry.claim(_OWNER)
            try:
                await self._start_retrying(band, bin_hz)
            except BaseException:              # including asyncio.CancelledError
                await _finish(self._abort_start())
                raise
            if self._survey_info and self._survey_info["requested_s"]:
                self._survey_timer = asyncio.create_task(self._survey_countdown(self._survey_info["requested_s"]))

    async def _abort_start(self) -> None:
        self._survey = self._survey_info = None
        try:
            await self._end_process()
        finally:
            sdr_registry.release(_OWNER)

    async def end_capture(self) -> None:
        async with self._lock:
            await self._stop_locked()

    def clear(self) -> None:
        self.rows.clear()
        self.events.clear()
        self.history.clear()
        self.reset_calibration()
        self._dirty = True
        self._save_history(force=True)

    async def _survey_countdown(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        async with self._lock:
            await self._stop_locked("completed")

    def survey_status(self) -> dict:
        """Live progress while a survey runs; the last finished report's headline otherwise."""
        info, acc = self._survey_info, self._survey
        if info is not None and acc is not None:
            return {
                "running": self.running, "id": info["id"], "meta": info["meta"].as_dict(),
                "started_at": info["started_at"], "requested_duration_s": info["requested_s"],
                "elapsed_s": round(time.time() - info["started_at"], 1), "sweeps": acc.sweeps,
                "channels": acc.channels(self._survey_classifier(info["region"])),
                "groups": acc.groups(),
                "noise_floor": acc.noise_floor(),
            }
        return {"running": False, "last": self._last_report}

    def surveys(self) -> list:
        return self._survey_store.list() if self._survey_store else (
            [] if self._last_report is None else [summarize(self._last_report)])

    def get_survey(self, survey_id: str) -> Optional[dict]:
        if self._last_report is not None and self._last_report["id"] == survey_id:
            return self._last_report
        return self._survey_store.load(survey_id) if self._survey_store else None

    def survey_csv(self, survey_id: str) -> Optional[str]:
        report = self.get_survey(survey_id)
        return None if report is None else report_csv(report)

    def delete_survey(self, survey_id: str) -> bool:
        if not is_valid_id(survey_id):
            return False
        if self._last_report is not None and self._last_report["id"] == survey_id:
            self._last_report = None
        return self._survey_store.delete(survey_id) if self._survey_store else True

    async def _finalize_survey(self, reason: str) -> None:
        """Turn the running tally into a saved report. Called once when capture stops.

        Building it scores the last open block exactly (seconds on a Pi for a long block), so it runs in a
        worker thread rather than on the event loop."""
        info, acc = self._survey_info, self._survey
        self._survey = self._survey_info = None
        if info is None or acc is None or acc.sweeps == 0:
            return
        report = await asyncio.to_thread(
            build_report, acc, survey_id=info["id"], meta=info["meta"], region=info["region"], band=info["band"],
            settings=info["settings"], started_at=info["started_at"], ended_at=time.time(),
            requested_s=info["requested_s"], reason=reason, classify=self._survey_classifier(info["region"]),
        )
        self._last_report = report
        if self._survey_store is not None:
            try:
                self._survey_store.save(report)
            except OSError:
                logger.warning("lora-spectrum could not save survey %s", info["id"])

    def reset_calibration(self) -> None:
        self._cal_logged_ppm = None
        self._cal_logged_settled = 0
        tolerance = self.correlator.time_tol_s
        self.correlator = Correlator(time_tol_s=tolerance, settle_s=tolerance + 1.0)
        self._pending_packets.clear()

    def calibration(self) -> dict:
        return {
            **self.correlator.ppm_estimate(),
            "curve": self.correlator.detection_curve(),
            "packets_settled": self.correlator.settled,
            "channel_samples": self.correlator.channel_samples,
            "mode": self._mode,
            "running": self.running,
        }

    # -- data views -----------------------------------------------------------

    def status(self) -> dict:
        band = self._active_band if self.running and self._active_band else band_for(self.settings.region)
        return {
            "running": self.running,
            "mode": self._mode,
            "settings": self.settings.as_dict(),
            "band": {"lo_hz": band["lo_hz"], "hi_hz": band["hi_hz"], "name": band["name"]},
            "columns": min(_WATERFALL_COLUMNS, self._detector.n_bins if self._detector else _WATERFALL_COLUMNS),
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
        """History entries with the protocol guess and its evidence worked out from what was recorded."""
        entries = self.history.as_list()
        known = self._known_channel(entries)
        out = []
        for entry in entries:
            has_mean = entry.get("freq_n", 0) > 0
            freq = entry["freq_sum"] / entry["freq_n"] if has_mean else float(entry["freq_hz"])
            result = classify_channel(entry["region"], freq, widths_hz=entry.get("widths", []),
                                      confirmed=entry.get("confirmed", {}), legacy=not has_mean, known=known)
            shown = {k: v for k, v in entry.items() if k not in ("freq_sum", "freq_n", "widths")}
            shown.update({"mean_freq_hz": int(freq), "protocol": result["label"],
                          "confidence": result["confidence"], "evidence": result["evidence"]})
            out.append(shown)
        return out

    @staticmethod
    def bands() -> list:
        return band_list()

    # -- internals ------------------------------------------------------------

    def _rtl_power_command(self, band, bin_hz) -> list:
        cmd = ["rtl_power", "-f", "%d:%d:%d" % (band["lo_hz"], band["hi_hz"], bin_hz),
               "-i", "%g" % self.settings.interval_s, "-c", "20%"]
        if self.settings.gain_db > 0:
            cmd += ["-g", "%g" % self.settings.gain_db]
        if self.settings.ppm:
            # The setting is the dongle's error as the calibration estimate reports it (positive = reads high).
            # rtl_power -p moves the reading the other way, so the correction is passed negated
            # (measured: -p 17 raised a +17.9 ppm reading to +35.1 ppm; -p -17 brought it to -1.1 ppm).
            cmd += ["-p", "%d" % -self.settings.ppm]
        cmd.append("-")
        if shutil.which("stdbuf"):
            # rtl_power block-buffers a pipe; line buffering keeps burst times honest.
            cmd = ["stdbuf", "-oL"] + cmd
        return cmd

    async def _start_retrying(self, band, bin_hz) -> None:
        cmd = self._rtl_power_command(band, bin_hz)
        last = ""
        for attempt in range(_START_RETRIES):
            self._last_error = ""
            self._proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            stderr_task = asyncio.create_task(self._read_stderr(self._proc))
            self._tasks = [stderr_task]        # tracked from the start, so a cancelled start cleans it up
            await asyncio.sleep(_START_CHECK_SECS)
            if self._proc.returncode is None:
                self._tasks.append(asyncio.create_task(self._read_stdout(self._proc)))
                return
            await asyncio.gather(stderr_task, return_exceptions=True)
            self._tasks = []
            last = self._last_error or "rtl_power exited with code %s" % self._proc.returncode
            self._proc = None
            await asyncio.sleep(_DEVICE_SETTLE_SECS)
        raise RuntimeError(last)

    async def _stop_locked(self, reason: str = "stopped") -> None:
        timer, self._survey_timer = self._survey_timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        await self._end_process()
        sdr_registry.release(_OWNER)
        await self._finalize_survey(reason)
        self._save_history(force=True)

    async def _end_process(self) -> None:
        """End rtl_power and wait for it and its reader tasks."""
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=_TERM_GRACE_SECS)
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
            timer, self._survey_timer = self._survey_timer, None
            if timer is not None:
                timer.cancel()
            await self._finalize_survey("error")
            self._save_history(force=True)

    async def _read_stderr(self, proc) -> None:
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").strip()
                if _ERROR_RE.search(text) and not _PPM_SET_RE.match(text):
                    self._last_error = text[:200]
        except asyncio.CancelledError:
            raise

    def _handle_line(self, line: str) -> None:
        hop = parse_rtl_power_line(line)
        if hop is None:
            return
        if self._mode == "calibrate":
            row = self._calibrate_row(hop)
        else:
            if self._assembler is None or self._detector is None:
                return
            row = self._assembler.add(hop)
        if row is None:
            return
        now = time.time()
        emissions, floor = self._detector.process(row)
        if self._survey is not None:
            self._survey.add_row(row, now)
        self._seq += 1
        self._sweeps += 1
        self._noise_floor = round(floor, 1)
        self._last_sweep_at = now
        self.rows.append({"seq": self._seq, "t": now, "v": downsample_max(row, _WATERFALL_COLUMNS)})
        region = self.settings.region
        new_bursts = [em for em in emissions if em.new]
        self._correlate(now, new_bursts)
        ppm = self.correlator.ppm_estimate()["ppm"]
        for em in new_bursts:
            centroid = em.centroid_hz or em.center_hz
            best_hz = centroid if ppm is None else centroid * (1 - ppm * 1e-6)
            if self._survey is not None:
                self._survey.add_burst(em.center_hz, best_hz, em.core_width_hz or em.width_hz)
            self.events.append({
                "t": now, "region": region, "freq_hz": int(em.center_hz), "width_hz": int(em.width_hz),
                "peak_db": round(em.peak_db, 1), "snr_db": round(em.snr_db, 1), "protocol": "unknown",
                "centroid_hz": int(centroid),
                "freq_corrected_hz": None if ppm is None else int(centroid * (1 - ppm * 1e-6)),
            })
            if self._mode != "calibrate":
                self.history.record(region, em.center_hz, em.core_width_hz or em.width_hz, em.peak_db, now, best_hz)
                self._dirty = True
        self._save_history()

    def _calibrate_row(self, hop):
        """In calibrate mode one hop is the whole row; (re)build the detector on its real grid."""
        n = len(hop.powers)
        if self._detector is None or self._detector.n_bins != n or self._detector.bin_hz != hop.step_hz:
            self._detector = BurstDetector(
                n, hop.step_hz, hop.lo_hz, threshold_db=self.settings.threshold_db,
            )
            self._active_band = {"lo_hz": hop.lo_hz, "hi_hz": hop.hi_hz,
                                 "name": (self._active_band or {}).get("name", "Calibration")}
        return list(hop.powers)

    def _accepts(self, em) -> bool:
        """Calibrate mode: is *em* a strong, channel-sized burst centred on the channel?"""
        if self._mode != "calibrate" or self._radio is None:
            return False
        centre, bandwidth = self._radio
        return bool(
            em.mid_hz and em.snr_db >= _CAL_MIN_SNR_DB
            and abs(em.mid_hz - centre) <= _CAL_MAX_OFFSET_FRACTION * bandwidth
            and _CAL_WIDTH_RATIO[0] <= em.core_width_hz / bandwidth <= _CAL_WIDTH_RATIO[1]
        )

    def _channel_samples(self, now: float, new_bursts: list) -> None:
        """Calibrate mode: strong bursts on the concentrator's channel give offset samples."""
        if self._mode != "calibrate" or self._radio is None:
            return
        centre, bandwidth = self._radio
        for em in new_bursts:
            near = abs((em.centroid_hz or em.center_hz) - centre) <= bandwidth
            ok = self._accepts(em)
            if near:
                self.correlator.note_burst(now, centre, em.mid_hz, em.centroid_hz or em.center_hz,
                                           em.snr_db, em.width_hz, em.core_width_hz, ok)
            if ok:
                self.correlator.add_channel_sample(now, centre, em.mid_hz, em.snr_db, em.core_width_hz)

    def _correlate(self, now: float, new_bursts: list) -> None:
        band = self._active_band or band_for(self.settings.region)
        self._channel_samples(now, new_bursts)
        while self._pending_packets:
            obs = self._pending_packets.popleft()
            if self._sweeps > _CALIBRATION_WARMUP_SWEEPS and band["lo_hz"] <= obs.freq_hz <= band["hi_hz"]:
                self.correlator.add_packet(obs)
        for em in new_bursts:
            self.correlator.add_burst(BurstObs(
                t=now, freq_hz=em.centroid_hz or em.center_hz, width_hz=em.width_hz, snr_db=em.snr_db,
                profile=em.profile, profile_lo_hz=em.profile_lo_hz,
                bin_hz=self._detector.bin_hz if self._detector else self.settings.bin_khz * 1000.0,
                mid_hz=em.mid_hz, core_width_hz=em.core_width_hz, accepted=self._accepts(em),
            ))
        self.correlator.settle(now)
        self._confirm_matches(now)
        self._write_match_log()
        self._log_calibration()

    def _confirm_matches(self, now: float) -> None:
        """A burst the concentrator also decoded labels its channel with the decoded protocol."""
        matches = self.correlator.drain_matches()
        if self._mode == "calibrate":
            return
        region = self.settings.region
        for packet, burst in matches:
            if packet.protocol not in LABELS:
                continue
            self.history.note_confirmed(region, burst.freq_hz, packet.protocol, now)
            if self._survey is not None:
                self._survey.note_confirmed(burst.freq_hz, packet.protocol)
            self._dirty = True

    def _known_channel(self, entries=None) -> Optional[tuple]:
        """The concentrator's own channel with the protocol it has decoded there, or None."""
        if self._radio is None:
            return None
        centre, bandwidth = self._radio
        counts: dict = {}
        for entry in (self.history.as_list() if entries is None else entries):
            if abs(entry["freq_hz"] - centre) <= bandwidth / 2 + self.history.resolution_hz:
                for proto, n in entry.get("confirmed", {}).items():
                    counts[proto] = counts.get(proto, 0) + n
        counts = {k: v for k, v in counts.items() if k in LABELS and v}
        if not counts:
            return None
        label = max(counts, key=counts.get)
        return (centre, bandwidth, label, counts[label])

    def _survey_classifier(self, region: str):
        known = self._known_channel()

        def classify(evidence: dict) -> dict:
            freq = evidence["freq_hz"]
            if freq is None and not evidence["confirmed"]:
                return {"label": "unknown", "confidence": "guess", "candidates": [], "evidence": [
                    "energy with no discrete burst located here (steady, or too short for the sweep to separate)"]}
            return classify_channel(region, freq, widths_hz=evidence["widths_hz"], confirmed=evidence["confirmed"],
                                    legacy=evidence["spread_hz"] > 60_000.0, known=known)
        return classify

    def _write_match_log(self) -> None:
        """Append each settled packet's outcome to matches.jsonl (capped) for offline analysis."""
        records = self.correlator.drain_records()
        path = self._match_log_path
        if not records or path is None:
            return
        try:
            if path.exists() and path.stat().st_size > _MATCH_LOG_MAX_BYTES:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                for record in records:
                    handle.write(json.dumps(record, separators=(",", ":")) + "\n")
        except OSError:
            logger.warning("lora-spectrum could not write its match log")

    def _log_calibration(self) -> None:
        """Log when the ppm estimate moves, and a periodic summary while packets keep arriving."""
        tick = time.monotonic()
        if tick - self._cal_logged_at < _CAL_LOG_MIN_GAP_SECS:
            return
        est = self.correlator.ppm_estimate()
        ppm = est["ppm"]
        moved = ppm is not None and (
            self._cal_logged_ppm is None or abs(ppm - self._cal_logged_ppm) >= _CAL_LOG_PPM_STEP)
        settled = self.correlator.settled
        due = tick - self._cal_logged_at >= _CAL_LOG_SUMMARY_SECS and settled != self._cal_logged_settled
        if not (moved or due):
            return
        logger.info(
            "lora-spectrum calibration: dongle %s [%s] (spread %s ppm, %d samples; raw %s, %d referenced; "
            "applied -p %d); %d packets settled, %d seen",
            "n/a" if ppm is None else "%+.2f ppm" % ppm, est["source"], est["spread_ppm"], est["n"],
            "n/a" if est["raw_ppm"] is None else "%+.2f ppm" % est["raw_ppm"], est["referenced_n"],
            self.settings.ppm, settled, self.correlator.seen,
        )
        self._cal_logged_at = tick
        self._cal_logged_settled = settled
        if ppm is not None:
            self._cal_logged_ppm = ppm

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
