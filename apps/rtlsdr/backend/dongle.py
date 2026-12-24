"""The RTL-SDR dongle itself, independent of any receiver: find it, reset it, check that it still streams.

A reset is the software equivalent of unplugging and replugging (the kernel's USBDEVFS_RESET). It helps
when a dongle is still on the bus but has stopped sending samples. It cannot revive one that has dropped
off the bus, and the kernel may retry for the best part of a minute on a dongle that no longer answers.
So the work runs in a daemon thread, which can block neither the dashboard nor Meshpoint's shutdown, and
the dongle stays reserved in sdr_registry until that thread is really finished.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from typing import Optional

from src.audio import sdr_registry

try:
    import fcntl
except ImportError:  # not Linux; reset reports that it is unsupported
    fcntl = None

logger = logging.getLogger(__name__)

OWNER = "dongle-reset"
SYSFS_USB = "/sys/bus/usb/devices"
DEV_USB = "/dev/bus/usb"
# <linux/usbdevice_fs.h>
USBDEVFS_RESET = 0x5514
USBDEVFS_CLAIMINTERFACE = 0x8004550F
USBDEVFS_RELEASEINTERFACE = 0x80045510

RETURN_WAIT_S = 6.0        # for the dongle to reappear after a reset
CHECK_SAMPLES = 1_024_000  # one second at CHECK_RATE
CHECK_RATE = 1_024_000
CHECK_TIMEOUT_S = 8.0

# USB vendor:product IDs librtlsdr drives (its known-devices table).
KNOWN_RTL_IDS = frozenset({
    "0bda:2832", "0bda:2838", "0413:6680", "0413:6f0f", "0458:707f", "0ccd:00a9", "0ccd:00b3", "0ccd:00b4",
    "0ccd:00b5", "0ccd:00b7", "0ccd:00b8", "0ccd:00b9", "0ccd:00c0", "0ccd:00c6", "0ccd:00d3", "0ccd:00d7",
    "0ccd:00e0", "1554:5020", "15f4:0131", "15f4:0133", "185b:0620", "185b:0650", "185b:0680", "1b80:d393",
    "1b80:d394", "1b80:d395", "1b80:d397", "1b80:d398", "1b80:d39d", "1b80:d3a4", "1b80:d3a8", "1b80:d3af",
    "1b80:d3b0", "1d19:1101", "1d19:1102", "1d19:1103", "1d19:1104", "1f4d:a803", "1f4d:b803", "1f4d:c803",
    "1f4d:d286", "1f4d:d803",
})

REPLUG = "Unplug it and plug it back in, or restart the device."


class DongleError(Exception):
    """A reset that did not work, with a message for the user."""


def _read(*parts: str) -> str:
    try:
        with open(os.path.join(*parts)) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def find_dongles(root: str = SYSFS_USB) -> list:
    """RTL-SDR dongles on the bus, read from sysfs without opening them. ``id`` is the USB port path."""
    try:
        ports = sorted(os.listdir(root))
    except OSError:
        return []
    found = []
    for port in ports:
        usb_id = "%s:%s" % (_read(root, port, "idVendor"), _read(root, port, "idProduct"))
        bus, dev = _read(root, port, "busnum"), _read(root, port, "devnum")
        if usb_id not in KNOWN_RTL_IDS or not (bus.isdecimal() and dev.isdecimal()):
            continue
        name = " ".join(x for x in (_read(root, port, "manufacturer"), _read(root, port, "product")) if x)
        found.append({"id": port, "name": name or usb_id, "serial": _read(root, port, "serial"),
                      "usb_id": usb_id, "node": "%s/%03d/%03d" % (DEV_USB, int(bus), int(dev))})
    return found


def _same_device(a: dict, b: dict) -> bool:
    """Best effort: whether *a* and *b* look like the same physical dongle, not a swap on the same port.
    Serial numbers are not always present (and many share "00000001"), so a match is only ruled out when a
    field that both carry disagrees."""
    for key in ("usb_id", "serial"):
        if a.get(key) and b.get(key) and a[key] != b[key]:
            return False
    return True


def usb_reset(node: str) -> None:
    """Reset one USB device. Refuses if a program or kernel driver is using it. Can block for a long time."""
    if fcntl is None:
        raise DongleError("USB reset is only available on Linux.")
    try:
        fd = os.open(node, os.O_RDWR)
    except PermissionError:
        raise DongleError("Meshpoint is not allowed to open the dongle. Check the rtl-sdr udev rules.") from None
    except OSError as exc:
        raise DongleError("The dongle could not be opened (%s). %s" % (exc.strerror, REPLUG)) from None
    interface = struct.pack("I", 0)
    try:
        try:
            fcntl.ioctl(fd, USBDEVFS_CLAIMINTERFACE, interface)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                raise DongleError("Another program or the kernel's DVB-T driver is using the dongle. "
                                  "Stop it first.") from None
            raise
        # Hold the interface claimed across the reset, so nothing else can grab the device in the gap
        # between claiming and resetting. The reset re-enumerates it, after which the release can fail
        # with ENODEV/ENOENT -- that is expected and harmless.
        try:
            fcntl.ioctl(fd, USBDEVFS_RESET, 0)
        finally:
            try:
                fcntl.ioctl(fd, USBDEVFS_RELEASEINTERFACE, interface)
            except OSError:
                pass
    except OSError as exc:
        raise DongleError("The dongle did not answer the reset (%s). %s" % (exc.strerror, REPLUG)) from None
    finally:
        os.close(fd)


class DongleManager:
    """Plugin service behind the Dongle panel. One reset at a time."""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._stopping = False
        self._state = "idle"
        self._result: Optional[dict] = None

    async def start(self) -> None:
        """Nothing to start: the dongle is only touched on request."""

    async def stop(self) -> None:
        # Take the lock so this races cleanly with ``_check_samples``: either we see its process and
        # kill it, or it sees ``_stopping`` and never launches one after we have returned.
        with self._proc_lock:
            self._stopping = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def status(self) -> dict:
        dongles = [{k: d[k] for k in ("id", "name", "serial")} for d in find_dongles()]
        return {"dongles": dongles, "owner": sdr_registry.current_owner(), "state": self._state,
                "last_reset": self._result}

    def begin_reset(self, dongle_id: str) -> None:
        """Reserve the dongle and start resetting it. LookupError: not plugged in. RuntimeError: in use."""
        dongle = next((d for d in find_dongles() if d["id"] == dongle_id), None)
        if dongle is None:
            raise LookupError("That dongle is no longer plugged in.")
        if self._stopping or sdr_registry.current_owner() == OWNER:
            raise RuntimeError("A reset is already running.")
        sdr_registry.claim(OWNER)
        self._state, self._result = "resetting", None
        self._thread = threading.Thread(target=self._work, args=(dongle,), name=OWNER, daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            self._state = "idle"
            sdr_registry.release(OWNER)
            raise

    def _work(self, dongle: dict) -> None:
        ok, message = False, "The reset failed unexpectedly. See the Meshpoint log."
        try:
            usb_reset(dongle["node"])
            self._wait_until_back(dongle)
            self._state = "checking"
            ok, message = self._check_samples()
        except DongleError as exc:
            message = str(exc)
        except Exception:
            logger.exception("RTL-SDR reset failed")
        finally:
            (logger.info if ok else logger.warning)("RTL-SDR reset (%s): %s", dongle["name"], message)
            self._result = {"ok": ok, "message": message, "at": time.time()}
            self._state = "idle"
            sdr_registry.release(OWNER)

    def _wait_until_back(self, original: dict) -> None:
        """The kernel may re-enumerate the dongle under a new device number, but on the same port. Guard
        against a different dongle being plugged into that port meanwhile: a swap must not be mistaken for
        the original recovering."""
        end = time.monotonic() + RETURN_WAIT_S
        time.sleep(0.5)
        while True:
            back = next((d for d in find_dongles() if d["id"] == original["id"] and os.path.exists(d["node"])), None)
            if back is not None:
                if not _same_device(original, back):
                    raise DongleError("A different dongle is now on that USB port; the one that was reset "
                                      "may have been unplugged. " + REPLUG)
                return
            if time.monotonic() >= end:
                raise DongleError("The dongle did not come back after the reset. " + REPLUG)
            time.sleep(0.25)

    def _check_samples(self) -> tuple:
        """Read about a second of samples. A stalled dongle opens normally but never delivers any."""
        if len(find_dongles()) > 1:
            return True, "Reset done. Not tested, because several dongles are plugged in."
        exe = shutil.which("rtl_sdr")
        if exe is None:
            return True, "Reset done. Not tested, because rtl_sdr is not installed."
        with self._proc_lock:
            if self._stopping:
                # A shutdown arrived before we launched: do not start a process that would outlive stop().
                return False, "Reset done. Not tested, because Meshpoint is shutting down."
            proc = self._proc = subprocess.Popen(
                [exe, "-f", "100000000", "-s", str(CHECK_RATE), "-n", str(CHECK_SAMPLES), "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out, err = proc.communicate(timeout=CHECK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()          # the dongle stays reserved until rtl_sdr has let go of it
        finally:
            with self._proc_lock:
                self._proc = None
        if len(out) >= CHECK_SAMPLES * 2:
            return True, "Reset done. The dongle is sending samples."
        if re.search(rb"usb_claim_interface error -6", err):
            return False, "Reset done, but another program took the dongle before it could be tested."
        return False, "The dongle was reset but is still not sending samples. " + REPLUG
