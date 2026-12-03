"""Bring Tailscale up from the rtl_tcp tab, through tailscaled's local API (the unix socket the
tailscale CLI and GUI clients use). Stdlib only; blocking, so call it from a worker thread.

Why the local API and not ``tailscale up``: ``tailscale up`` refuses to run unless every non-default
setting is repeated on its command line, so a plugin calling it would either fail or reset settings.
Setting ``WantRunning`` through the API changes nothing else.

Reading status works for any local user. Changing anything needs root or the Tailscale *operator*
user, so the meshpoint service account needs a one-time grant on the device:
``sudo tailscale set --operator=meshpoint``. Without it, start() raises with that command.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
from typing import Optional

SOCKET_PATHS = ("/var/run/tailscale/tailscaled.sock", "/run/tailscale/tailscaled.sock")
OPERATOR_SETUP = "sudo tailscale set --operator=meshpoint"
DAEMON_SETUP = "sudo systemctl start tailscaled"
_TIMEOUT = 5.0
_STATUS_TIMEOUT = 1.0     # status is read on every tab poll, from the event loop
_AUTH_URL_WAIT_SECS = 10.0


class TailscaleError(RuntimeError):
    pass


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = _TIMEOUT) -> None:
        super().__init__("local-tailscaled.sock", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


class TailscaleClient:
    def __init__(self, socket_paths=SOCKET_PATHS) -> None:
        self._paths = tuple(socket_paths)

    def _request(self, method: str, path: str, body: Optional[dict] = None, timeout: float = _TIMEOUT) -> tuple:
        last: Optional[OSError] = None
        for sock_path in self._paths:
            conn = _UnixConnection(sock_path, timeout)
            try:
                payload = None if body is None else json.dumps(body).encode()
                headers = {"Sec-Tailscale": "localapi"}
                if payload is not None:
                    headers["Content-Type"] = "application/json"
                conn.request(method, "/localapi/v0/" + path, body=payload, headers=headers)
                res = conn.getresponse()
                return res.status, res.read()
            except (FileNotFoundError, ConnectionRefusedError) as exc:
                last = exc
                continue
            except OSError as exc:
                raise TailscaleError("Could not talk to tailscaled: %s" % exc) from exc
            finally:
                conn.close()
        raise TailscaleError("tailscaled is not running on this device. Start it with: %s" % DAEMON_SETUP) from last

    def status(self) -> dict:
        """``{"daemon": bool, "state": str|None, "auth_url": str, "ips": [...]}``; never raises."""
        try:
            code, data = self._request("GET", "status?peers=false", timeout=_STATUS_TIMEOUT)
        except TailscaleError:
            return {"daemon": False, "state": None, "auth_url": "", "ips": []}
        if code != 200:
            return {"daemon": True, "state": None, "auth_url": "", "ips": []}
        try:
            info = json.loads(data)
        except ValueError:
            info = {}
        return {"daemon": True, "state": info.get("BackendState"), "auth_url": info.get("AuthURL") or "",
                "ips": [ip for ip in (info.get("TailscaleIPs") or []) if ":" not in ip]}

    def _write(self, method: str, path: str, body: Optional[dict] = None) -> None:
        code, data = self._request(method, path, body)
        if code == 403:
            raise TailscaleError("Meshpoint is not allowed to control Tailscale. On the device, run once: %s"
                                 % OPERATOR_SETUP)
        if code >= 300:
            raise TailscaleError("tailscaled refused (%d): %s" % (code, data.decode(errors="replace").strip()[:200]))

    def start(self) -> dict:
        """Bring Tailscale up. Returns ``{"state": ..., "auth_url": ...}``; a non-empty auth_url means
        someone must open it in a browser to log this device in. Raises TailscaleError."""
        st = self.status()
        if not st["daemon"]:
            raise TailscaleError("tailscaled is not running on this device. Start it with: %s" % DAEMON_SETUP)
        state = st["state"]
        if state in ("Running", "Starting"):
            return {"state": state, "auth_url": ""}
        if state == "NeedsMachineAuth":
            raise TailscaleError("This device is waiting for approval in the Tailscale admin console")
        if state == "Stopped":
            self._write("PATCH", "prefs", {"WantRunningSet": True, "WantRunning": True})
            return {"state": self.status()["state"] or "Starting", "auth_url": ""}
        # NeedsLogin, NoState or unknown: start an interactive login and hand back its URL.
        if st["auth_url"]:
            return {"state": state, "auth_url": st["auth_url"]}
        self._write("POST", "login-interactive")
        deadline = time.monotonic() + _AUTH_URL_WAIT_SECS
        while time.monotonic() < deadline:
            st = self.status()
            if st["auth_url"] or st["state"] in ("Running", "Starting"):
                return {"state": st["state"], "auth_url": st["auth_url"]}
            time.sleep(0.3)
        raise TailscaleError("Tailscale did not offer a login link; try `sudo tailscale up` on the device")
