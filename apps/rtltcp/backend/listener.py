"""rtl_tcp I/Q server: lets SDR software on another computer use this device's RTL-SDR.

rtl_tcp opens the dongle, listens on one TCP port and streams raw 8-bit I/Q to one client at a time.
The client controls frequency, sample rate, gain, ppm and (in rtl-sdr 2.x) the bias tee. rtl_tcp has
no authentication and no encryption, so *where it listens* decides who can use it:

``localhost``  127.0.0.1 only (default). Reach it through an SSH tunnel.
``tailscale``  this device's Tailscale address: only devices on your tailnet, encrypted by Tailscale.
``all``        0.0.0.0: anyone who can reach this device on the network.

The choice can only change while the server is stopped. A bad configured value falls back to
``localhost``: it never widens access by mistake.

Antenna power (bias tee): only on dongles known to have a software-switchable one (dongle.py: RTL-SDR
Blog models, or declared with ``bias_tee_capable``). There, ``bias_tee`` starts rtl_tcp with ``-T``, and
because a client can also switch it on, every stop runs ``rtl_biast -b 0`` (while the dongle is still
claimed) so the next receiver gets an unpowered antenna connector. On other dongles -T and rtl_biast
would drive a GPIO that may be wired to something else, so the plugin never uses them there.

rtl_tcp itself listens only on a private 127.0.0.1 port; relay.py is its one client and serves the
outside world on the chosen address, so the plugin sees the stream (waterfall) and every tuning command
(frequency labels). rtl_tcp's status lines go to stdout, which is block-buffered on a pipe, so readiness
is read from /proc/net/tcp. rtl_tcp 2.0 catches SIGTERM without exiting, so stopping escalates to SIGKILL.

Only one receiver may hold the dongle at a time (src/audio/sdr_registry.py).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import shutil
import signal
import socket
import time
from typing import Optional

from src.audio import sdr_registry

from . import dongle, netinfo
from .relay import IqRelay

logger = logging.getLogger(__name__)

BIND_MODES = ("localhost", "tailscale", "all")
DEFAULT_BIND = "localhost"
DEFAULT_PORT = 1234
DEFAULT_SAMPLE_RATE = 1_024_000
DEFAULT_FREQUENCY_HZ = 100_000_000
_IDLE_STOP_SECS = 600  # mirrors the other receivers
_IDLE_CHECK_SECS = 30
_LISTEN_WAIT_SECS = 4.0
_DEVICE_SETTLE_SECS = 0.4
_START_RETRIES = 3
_TERM_GRACE_SECS = 1.5
_BIAS_OFF_TIMEOUT_SECS = 8.0
_OWNER = "rtltcp"

_ERROR_RE = re.compile(r"failed|error|cannot|could not|invalid|no supported|usb_|in use", re.IGNORECASE)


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
        logger.error("rtltcp cleanup failed", exc_info=task.exception())


class RtlTcpListener:
    """Owns one rtl_tcp process."""

    def __init__(self, bind: str = DEFAULT_BIND, port: int = DEFAULT_PORT, sample_rate: int = DEFAULT_SAMPLE_RATE,
                 gain_db: Optional[float] = None, ppm: int = 0, frequency_mhz: Optional[float] = None,
                 keep_running: bool = False, bias_tee: bool = False, bias_tee_capable: bool = False) -> None:
        self.bind = self.validate_bind(bind)
        self.bias_tee = bias_tee is True
        self.bias_tee_override = bias_tee_capable is True
        self.port = self.validate_port(port)
        self.sample_rate = self.validate_sample_rate(sample_rate)
        self.gain_db = None if gain_db is None else self.validate_gain(gain_db)
        self.ppm = self.validate_ppm(ppm)
        self.frequency_hz = DEFAULT_FREQUENCY_HZ if frequency_mhz is None else self.validate_frequency(frequency_mhz)
        self._keep_running = keep_running
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._stdout_task: Optional[asyncio.Task] = None
        self._exit_task: Optional[asyncio.Task] = None
        self._idle_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._transitioning = False       # a start or stop is in progress: exposure must not change
        self._last_error = ""
        self._last_poll_at = 0.0
        self._last_client_at = 0.0
        self._bound_address: Optional[str] = None
        self._started_at: Optional[float] = None
        self._relay: Optional[IqRelay] = None
        self._internal_port = 0
        self._bias_note = ""              # outcome of the last switch-off at stop
        self._session_bias = False        # this run's dongle has a switchable bias tee

    @classmethod
    def from_config(cls, cfg: dict) -> "RtlTcpListener":
        """Build from ``plugins.rtltcp``; any invalid value falls back to its default with a warning."""
        kwargs = {}
        checks = {"bind": cls.validate_bind, "port": cls.validate_port, "sample_rate": cls.validate_sample_rate,
                  "gain_db": cls.validate_gain, "ppm": cls.validate_ppm, "frequency_mhz": cls.validate_frequency}
        for key, check in checks.items():
            value = cfg.get(key)
            if value is None:
                continue
            try:
                check(value)
            except ValueError as exc:
                logger.warning("rtltcp: ignoring plugins.rtltcp.%s (%s)", key, exc)
                continue
            kwargs[key] = value
        return cls(keep_running=cfg.get("keep_running") is True, bias_tee=cfg.get("bias_tee") is True,
                   bias_tee_capable=cfg.get("bias_tee_capable") is True, **kwargs)

    # -- validation -------------------------------------------------------------------------

    @staticmethod
    def validate_bind(value) -> str:
        if value not in BIND_MODES:
            raise ValueError("Choose who can connect: %s" % ", ".join(BIND_MODES))
        return value

    @staticmethod
    def validate_port(value) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 1024 <= value <= 65535:
            raise ValueError("Port must be a whole number from 1024 to 65535")
        return value

    @staticmethod
    def validate_sample_rate(value) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Sample rate must be a whole number of samples per second")
        if not (225_001 <= value <= 300_000 or 900_001 <= value <= 3_200_000):
            raise ValueError("Sample rate must be 225001-300000 or 900001-3200000 S/s (RTL2832 limits)")
        return value

    @staticmethod
    def validate_gain(value) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 60:
            raise ValueError("Gain must be 0-60 dB")
        return float(value)

    @staticmethod
    def validate_ppm(value) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not -200 <= value <= 200:
            raise ValueError("ppm must be a whole number from -200 to 200")
        return value

    @staticmethod
    def validate_frequency(value) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Enter a frequency in MHz")
        number = float(value)
        if not math.isfinite(number) or not 24 <= number <= 1766:
            raise ValueError("Frequency must be between 24 and 1766 MHz")
        return round(number * 1e6)

    # -- state ----------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def busy(self) -> bool:
        """Running, or a start/stop is under way. While busy, who-can-connect and antenna power are
        frozen: a change then could take effect against a different bound address than it reports."""
        return self.running or self._transitioning

    @staticmethod
    def resolve_address(bind: str) -> str:
        """The address rtl_tcp should listen on for *bind*. Raises RuntimeError if Tailscale is not up."""
        if bind == "localhost":
            return "127.0.0.1"
        if bind == "all":
            return "0.0.0.0"
        address = netinfo.tailscale_ipv4()
        if not address:
            raise RuntimeError("Tailscale is not running on this device (no %s address)" % netinfo.TAILSCALE_INTERFACE)
        return address

    def set_bind(self, bind: str) -> None:
        """Change who can connect. Only while fully stopped (not mid start/stop), so a running server,
        or one starting up, never has its exposure changed out from under the address it bound."""
        bind = self.validate_bind(bind)
        if self.busy:
            raise ValueError("Stop the server before changing who can connect")
        self.bind = bind

    def set_bias_tee(self, value: bool, info: Optional[dict] = None) -> None:
        """Antenna power at the next start. Only while stopped: rtl_tcp applies -T at startup only.
        *info* is a ``dongle_info()`` result the caller already has."""
        if self.busy:
            raise ValueError("Stop the server before changing antenna power")
        if value:
            info = info or self.dongle_info()
            if not info["bias_tee_capable"]:
                raise ValueError("Antenna power is not available: %s" % info["reason"])
        self.bias_tee = bool(value)

    def dongle_info(self) -> dict:
        """Reads sysfs, so call it in a worker thread from the event loop."""
        return dongle.describe(override=self.bias_tee_override)

    def host_info(self) -> dict:
        """What the status reads from the operating system. Blocking: see ``current_status``."""
        return {"dongle": self.dongle_info(), "tailscale_address": netinfo.tailscale_ipv4()}

    def set_keep_running(self, value: bool) -> None:
        """Switch keep-running on/off, effective immediately. Call from the event loop."""
        self._keep_running = bool(value)
        if not self.running:
            return
        if self._keep_running:
            if self._idle_task is not None:
                self._idle_task.cancel()
                self._idle_task = None
        elif self._idle_task is None:
            self._last_poll_at = time.monotonic()
            self._idle_task = asyncio.get_running_loop().create_task(self._idle_watchdog())

    def _client(self) -> Optional[dict]:
        client = self._relay.client if self._relay is not None and self.running else None
        if client:
            self._last_client_at = time.monotonic()
        return client

    def iq(self, since: int = 0) -> dict:
        """Waterfall data: I/Q snapshots newer than *since*, each with the tuning it was taken at."""
        relay = self._relay if self.running else None
        return {
            "running": relay is not None,
            "session": relay.session if relay else None,   # changes on every (re)start; the viewer
            "center_hz": relay.center_hz if relay else None,  # resets its sequence when this changes
            "sample_rate": relay.sample_rate if relay else None,
            "rows": relay.snapshots_since(since) if relay else [],
        }

    async def poll(self) -> dict:
        """Called by the status endpoint; marks activity for the idle watchdog."""
        self._last_poll_at = time.monotonic()
        return await self.current_status()

    async def current_status(self) -> dict:
        """``status()`` with the operating-system lookups done in a worker thread, so a slow one never
        holds up the dashboard's event loop. Routes use this."""
        return self.status(await asyncio.to_thread(self.host_info))

    def status(self, host: Optional[dict] = None) -> dict:
        host = host or self.host_info()
        client = self._client()
        relay = self._relay if self.running else None
        return {
            "running": self.running,
            "listening": bool(relay and relay.serving),
            "keep_running": self._keep_running,
            "bind": self.bind,
            "bind_modes": list(BIND_MODES),
            "address": self._bound_address if self.running else None,
            "port": self.port,
            "tailscale_address": host["tailscale_address"],
            "bias_tee": self.bias_tee,                      # the configured (admin) setting
            "dongle": host["dongle"],
            "bias_tee_active": self.running and self.bias_tee and self._session_bias,
            "bias_tee_allowed": bool(relay and relay.allow_bias_command),
            "bias_tee_client_request": relay.client_bias_on if relay else None,
            "bias_tee_note": self._bias_note,
            "sample_rate": self.sample_rate,
            "gain_db": self.gain_db,
            "ppm": self.ppm,
            "frequency_mhz": self.frequency_hz / 1e6,
            "tuned_hz": relay.center_hz if relay else None,
            "tuned_sample_rate": relay.sample_rate if relay else None,
            "relay": dict(relay.stats) if relay else None,
            "started_at": self._started_at if self.running else None,
            "clients": [client] if client else [],
            "last_error": self._last_error,
            "dongle_owner": sdr_registry.current_owner(),
        }

    # -- start / stop ---------------------------------------------------------------------

    def command(self, port: int, bias_ok: bool = True) -> list:
        """rtl_tcp on a private 127.0.0.1 *port*; the relay is its only client."""
        cmd = ["rtl_tcp", "-a", "127.0.0.1", "-p", str(port), "-f", str(self.frequency_hz),
               "-s", str(self.sample_rate), "-P", str(self.ppm)]
        if self.gain_db is not None:
            cmd += ["-g", "%g" % self.gain_db]
        if self.bias_tee and bias_ok:
            cmd.append("-T")
        return cmd

    async def start(self) -> None:
        """Raises RuntimeError if rtl_tcp is missing, Tailscale is down (tailscale mode), the dongle
        is held by another receiver, or rtl_tcp does not start listening. A failed or cancelled start
        stops rtl_tcp and releases the dongle before the error or the cancellation propagates."""
        if shutil.which("rtl_tcp") is None:
            raise RuntimeError("rtl_tcp not found on PATH (install the rtl-sdr package)")
        async with self._lock:
            if self.running:
                return
            # Freeze exposure for the whole start: self.bind / self.bias_tee are read here and must not
            # change while we await, or the relay would bind one address while status reports another.
            self._transitioning = True
            try:
                address = self.resolve_address(self.bind)
                info = await asyncio.to_thread(self.dongle_info)
                self._session_bias = info["bias_tee_capable"]
                if self.bias_tee and not self._session_bias:
                    self._bias_note = "antenna power setting ignored: %s" % info["reason"]
                    logger.warning("rtltcp: %s", self._bias_note)
                sdr_registry.claim(_OWNER)
                try:
                    await self._start_locked_retrying()
                    await self._start_relay(address)
                except BaseException:              # including asyncio.CancelledError
                    await _finish(self._abort_start())
                    raise
            finally:
                self._transitioning = False

    async def _abort_start(self) -> None:
        try:
            await self._stop_locked_no_release()
            if self._session_bias:
                await self._bias_off()
        finally:
            sdr_registry.release(_OWNER)

    async def stop(self) -> None:
        async with self._lock:
            self._transitioning = True
            try:
                # Run to the end even if this task is cancelled again: a half-done stop could leave
                # rtl_tcp alive while a later stop releases the dongle reservation out from under it.
                await _finish(self._stop_locked())
            finally:
                self._transitioning = False

    @staticmethod
    def _free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    async def _start_relay(self, address: str) -> None:
        # A remote client may switch antenna power only when the dongle can and the admin has turned it
        # on here. On a capable dongle left disabled, the client's bias-tee command is dropped.
        relay = IqRelay(self.frequency_hz, self.sample_rate,
                        allow_bias_command=self._session_bias and self.bias_tee,
                        on_lost=self._relay_lost)
        self._relay = relay                    # before starting it, so a failed or cancelled start closes it
        await relay.start(self._internal_port, address, self.port)
        self._bound_address = address
        self._started_at = time.time()
        self._last_poll_at = self._last_client_at = time.monotonic()
        if not self._keep_running:
            self._idle_task = asyncio.get_running_loop().create_task(self._idle_watchdog())
        logger.info("rtltcp serving on %s:%d (%s), rtl_tcp on 127.0.0.1:%d",
                    address, self.port, self.bind, self._internal_port)

    def _relay_lost(self, reason: str) -> None:
        """The relay lost rtl_tcp (it died or closed the connection): stop and release the dongle."""
        self._last_error = reason
        logger.warning("rtltcp: %s", reason)

        async def stop_after_loss():
            async with self._lock:
                if self._proc is not None:
                    await self._stop_locked()

        asyncio.get_running_loop().create_task(stop_after_loss())

    async def _start_locked(self) -> None:
        self._internal_port = self._free_port()
        cmd = self.command(self._internal_port, bias_ok=self._session_bias)
        logger.info("rtltcp starting: %s", " ".join(cmd))
        self._last_error = ""
        self._proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        loop = asyncio.get_running_loop()
        self._stderr_task = loop.create_task(self._stderr_loop(self._proc))
        self._stdout_task = loop.create_task(self._drain(self._proc.stdout))
        self._exit_task = loop.create_task(self._exit_watch(self._proc))

    async def _wait_listening(self) -> bool:
        deadline = time.monotonic() + _LISTEN_WAIT_SECS
        while time.monotonic() < deadline:
            if not self.running:
                return False
            if netinfo.process_tcp(self._proc.pid, self._internal_port)["listening"]:
                return True
            await asyncio.sleep(0.2)
        return False

    async def _start_locked_retrying(self) -> None:
        """Start rtl_tcp and wait until it listens; retry while the previous user may still hold the USB device."""
        for attempt in range(1, _START_RETRIES + 1):
            await self._start_locked()
            if await self._wait_listening():
                return
            reason = self._last_error or ("process exited" if not self.running else "not listening")
            logger.warning("rtltcp start attempt %d/%d failed (%s)", attempt, _START_RETRIES, reason)
            # Finish tearing down this attempt even if the start is cancelled now, so a cancelled
            # retry cannot orphan the rtl_tcp process it just launched.
            await _finish(self._stop_locked_no_release())
            self._last_error = reason
            if attempt < _START_RETRIES:
                await asyncio.sleep(_DEVICE_SETTLE_SECS)
        raise RuntimeError("rtl_tcp did not start: %s" % self._last_error)

    async def _stop_locked(self) -> None:
        had_process = self._proc is not None
        await self._stop_locked_no_release()
        if had_process and self._session_bias:
            await self._bias_off()
        sdr_registry.release(_OWNER)

    async def _bias_off(self) -> None:
        """Switch antenna power off after rtl_tcp exits (a client may have turned it on). Best effort."""
        if shutil.which("rtl_biast") is None:
            self._bias_note = "rtl_biast not found: antenna power may still be on"
            logger.warning("rtltcp: %s", self._bias_note)
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                "rtl_biast", "-b", "0", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            try:
                _, err = await asyncio.wait_for(proc.communicate(), timeout=_BIAS_OFF_TIMEOUT_SECS)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError("rtl_biast timed out")
            if proc.returncode != 0:
                lines = err.decode(errors="replace").strip().splitlines()
                raise RuntimeError(lines[-1] if lines else "rtl_biast exited with code %s" % proc.returncode)
            self._bias_note = "antenna power switched off at stop"
        except (OSError, RuntimeError) as exc:
            self._bias_note = "could not switch antenna power off: %s" % exc
            logger.warning("rtltcp: %s", self._bias_note)

    async def _stop_locked_no_release(self) -> None:
        relay, self._relay = self._relay, None
        if relay is not None:
            await relay.close()
        proc, self._proc = self._proc, None
        self._bound_address, self._started_at = None, None
        current = asyncio.current_task()
        for attr in ("_stderr_task", "_stdout_task", "_exit_task", "_idle_task"):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task is not None and task is not current:
                task.cancel()
        if proc is None or proc.returncode is not None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=_TERM_GRACE_SECS)
        except asyncio.TimeoutError:
            # rtl_tcp 2.0 reports "Signal caught, exiting!" and then hangs; SIGKILL releases the dongle.
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            await proc.wait()
        logger.info("rtltcp stopped")

    # -- background tasks ------------------------------------------------------------------

    async def _drain(self, stream) -> None:
        """Read and discard stdout so a full pipe never blocks rtl_tcp."""
        try:
            while await stream.read(65536):
                pass
        except asyncio.CancelledError:
            return

    async def _stderr_loop(self, proc) -> None:
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    return
                text = line.decode(errors="replace").rstrip()
                if not text:
                    continue
                logger.debug("rtl_tcp: %s", text)
                if _ERROR_RE.search(text):
                    self._last_error = text
        except asyncio.CancelledError:
            return

    async def _exit_watch(self, proc) -> None:
        """Release the dongle if rtl_tcp dies on its own (unplugged dongle, crash)."""
        try:
            await proc.wait()
        except asyncio.CancelledError:
            return
        if self._proc is proc:
            note = "rtl_tcp exited (code %s)" % proc.returncode
            self._last_error = "%s -- %s" % (self._last_error, note) if self._last_error else note
            logger.warning("rtltcp ended: %s", self._last_error)
            async with self._lock:
                if self._proc is proc:
                    await self._stop_locked()

    async def _idle_watchdog(self) -> None:
        """Stop when no client has been connected and nobody has watched the tab for a while."""
        try:
            while True:
                await asyncio.sleep(_IDLE_CHECK_SECS)
                self._client()
                idle = time.monotonic() - max(self._last_poll_at, self._last_client_at)
                if idle >= _IDLE_STOP_SECS:
                    logger.info("rtltcp idle for %.0f s with no client -- stopping", idle)
                    async with self._lock:
                        await self._stop_locked()
                    return
        except asyncio.CancelledError:
            return
