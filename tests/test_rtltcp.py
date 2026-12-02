"""rtl_tcp plugin: bind modes, config fallbacks, /proc parsing, process lifecycle and routes.

No radio hardware: the end-to-end test runs a fake ``rtl_tcp`` that really listens on a port and,
like rtl_tcp 2.0, ignores SIGTERM.
"""
import asyncio
import os
import socket
import stat
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.audit.dependencies import get_audit_writer
from src.api.auth import dependencies
from src.api.auth.jwt_session import JwtSessionService
from src.audio import sdr_registry

from apps.rtltcp.backend import listener as lmod
from apps.rtltcp.backend import netinfo, routes
from apps.rtltcp.backend.listener import RtlTcpListener

# /proc/net/tcp sample: a listener on 127.0.0.1:1234 (0x04D2), one client from 192.168.1.5:50000,
# and an unrelated connection on another port. Inodes 111/222/333.
PROC_TCP = textwrap.dedent("""\
      sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
       0: 0100007F:04D2 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1
       1: 0100007F:04D2 0501A8C0:C350 01 00000000:00000000 00:00000000 00000000  1000        0 222 1
       2: 0100007F:1F90 0501A8C0:C351 01 00000000:00000000 00:00000000 00000000  1000        0 333 1
""")


class NetinfoTests(unittest.TestCase):
    def test_listening_and_clients_on_the_port(self):
        out = netinfo.parse_tcp_table(PROC_TCP, 1234)
        self.assertTrue(out["listening"])
        self.assertEqual(out["clients"], [("192.168.1.5", 50000)])

    def test_only_the_process_sockets_count(self):
        out = netinfo.parse_tcp_table(PROC_TCP, 1234, inodes={"111"})
        self.assertEqual(out, {"listening": True, "clients": []})
        self.assertEqual(netinfo.parse_tcp_table(PROC_TCP, 1234, inodes=set()),
                         {"listening": False, "clients": []})

    def test_other_ports_are_ignored(self):
        self.assertEqual(netinfo.parse_tcp_table(PROC_TCP, 9999), {"listening": False, "clients": []})

    def test_missing_interface_has_no_address(self):
        self.assertIsNone(netinfo.interface_ipv4("nosuchif0"))
        self.assertEqual(netinfo.interface_ipv4("lo"), "127.0.0.1")


class ConfigTests(unittest.TestCase):
    def test_defaults_listen_on_localhost_only(self):
        listener = RtlTcpListener()
        self.assertEqual((listener.bind, listener.port), ("localhost", 1234))
        self.assertEqual(listener.resolve_address("localhost"), "127.0.0.1")

    def test_bad_config_values_fall_back_and_never_widen_access(self):
        with self.assertLogs(lmod.logger.name, "WARNING"):
            listener = RtlTcpListener.from_config(
                {"bind": "0.0.0.0", "port": 80, "sample_rate": 500_000, "gain_db": 99, "ppm": 1.5,
                 "keep_running": "yes"})
        self.assertEqual(listener.bind, "localhost")
        self.assertEqual((listener.port, listener.sample_rate, listener.gain_db, listener.ppm),
                         (1234, 1_024_000, None, 0))
        self.assertFalse(listener.status()["keep_running"])

    def test_good_config_values_are_used(self):
        listener = RtlTcpListener.from_config({"bind": "tailscale", "port": 5555, "sample_rate": 2_400_000,
                                               "gain_db": 30, "ppm": -3, "frequency_mhz": 433.92,
                                               "keep_running": True})
        self.assertEqual((listener.bind, listener.port, listener.ppm), ("tailscale", 5555, -3))
        self.assertTrue(listener.status()["keep_running"])

    def test_command_sets_starting_values_and_never_enables_bias_tee(self):
        listener = RtlTcpListener(port=5555, sample_rate=2_048_000, gain_db=30, ppm=-3, frequency_mhz=433.92)
        cmd = listener.command("127.0.0.1")
        self.assertEqual(cmd, ["rtl_tcp", "-a", "127.0.0.1", "-p", "5555", "-f", "433920000", "-s", "2048000",
                               "-P", "-3", "-g", "30"])
        self.assertNotIn("-T", RtlTcpListener().command("0.0.0.0"))

    def test_tailscale_mode_needs_tailscale(self):
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value=None):
            with self.assertRaises(RuntimeError):
                RtlTcpListener.resolve_address("tailscale")
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value="100.64.0.7"):
            self.assertEqual(RtlTcpListener.resolve_address("tailscale"), "100.64.0.7")
        self.assertEqual(RtlTcpListener.resolve_address("all"), "0.0.0.0")

    def test_bind_cannot_change_while_running(self):
        listener = RtlTcpListener()
        listener.set_bind("all")
        self.assertEqual(listener.bind, "all")
        listener._proc = mock.Mock(returncode=None, pid=1)
        with self.assertRaises(ValueError):
            listener.set_bind("localhost")
        self.assertEqual(listener.bind, "all")
        with self.assertRaises(ValueError):
            RtlTcpListener().set_bind("everyone")


FAKE_RTL_TCP = textwrap.dedent("""\
    #!{python}
    # Fake rtl_tcp: listens on -a/-p, serves zeros to each client, and ignores SIGTERM like rtl_tcp 2.0.
    import signal, socket, sys, threading
    args = sys.argv[1:]
    addr, port = args[args.index("-a") + 1], int(args[args.index("-p") + 1])
    signal.signal(signal.SIGTERM, lambda *a: sys.stderr.write("Signal caught, exiting!\\n"))
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((addr, port)); srv.listen(1)
    print("listening...")
    def serve(conn):
        try:
            conn.sendall(b"RTL0" + bytes(8))
            while True:
                conn.sendall(bytes(4096))
        except OSError:
            pass
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()
""")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
class EndToEndTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdr_registry._owner = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        exe = Path(tmp.name) / "rtl_tcp"
        exe.write_text(FAKE_RTL_TCP.format(python=sys.executable))
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        patcher = mock.patch.dict(os.environ, {"PATH": tmp.name + os.pathsep + os.environ.get("PATH", "")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.port = free_port()

    def tearDown(self):
        sdr_registry._owner = None

    async def test_serves_reports_clients_and_stops_despite_ignored_sigterm(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        try:
            self.assertTrue(listener.running)
            self.assertEqual(sdr_registry.current_owner(), "rtltcp")
            st = listener.status()
            self.assertTrue(st["listening"])
            self.assertEqual((st["address"], st["clients"]), ("127.0.0.1", []))

            reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            self.assertEqual((await reader.readexactly(4)), b"RTL0")
            for _ in range(20):
                st = listener.status()
                if st["clients"]:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(len(st["clients"]), 1)
            self.assertTrue(st["clients"][0]["address"].startswith("127.0.0.1:"))
            self.assertGreater(listener._last_client_at, 0)
            writer.close()
        finally:
            started = time.monotonic()
            await listener.stop()
        self.assertFalse(listener.running)
        self.assertIsNone(sdr_registry.current_owner())
        self.assertLess(time.monotonic() - started, 5)

    async def test_refuses_when_another_receiver_holds_the_dongle(self):
        sdr_registry._owner = "rtl433"
        listener = RtlTcpListener(port=self.port)
        with self.assertRaises(RuntimeError):
            await listener.start()
        self.assertFalse(listener.running)
        self.assertEqual(sdr_registry.current_owner(), "rtl433")

    async def test_port_in_use_fails_and_releases_the_dongle(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", self.port))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        listener = RtlTcpListener(port=self.port)
        with mock.patch.object(lmod, "_DEVICE_SETTLE_SECS", 0.01), mock.patch.object(lmod, "_LISTEN_WAIT_SECS", 0.5):
            with self.assertRaises(RuntimeError):
                await listener.start()
        self.assertFalse(listener.running)
        self.assertIsNone(sdr_registry.current_owner())

    async def test_tailscale_down_does_not_claim_the_dongle(self):
        listener = RtlTcpListener(bind="tailscale", port=self.port)
        with mock.patch.object(netinfo, "tailscale_ipv4", return_value=None):
            with self.assertRaises(RuntimeError):
                await listener.start()
        self.assertIsNone(sdr_registry.current_owner())

    async def test_unexpected_exit_releases_the_dongle(self):
        listener = RtlTcpListener(port=self.port)
        await listener.start()
        os.killpg(os.getpgid(listener._proc.pid), 9)
        for _ in range(50):
            if sdr_registry.current_owner() is None:
                break
            await asyncio.sleep(0.05)
        self.assertIsNone(sdr_registry.current_owner())
        self.assertFalse(listener.running)
        self.assertIn("exited", listener.status()["last_error"])


class IdleTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_connected_client_keeps_the_server_up(self):
        listener = RtlTcpListener()
        listener._proc = mock.Mock(returncode=None, pid=1)
        listener._last_poll_at = time.monotonic() - 10_000          # nobody watching the tab
        with mock.patch.object(netinfo, "process_tcp",
                               return_value={"listening": True, "clients": [("100.64.0.9", 4000)]}), \
                mock.patch.object(lmod, "_IDLE_CHECK_SECS", 0.01), \
                mock.patch.object(listener, "_stop_locked", mock.AsyncMock()) as stop:
            task = asyncio.create_task(listener._idle_watchdog())
            await asyncio.sleep(0.1)
            stop.assert_not_awaited()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_no_client_and_no_viewer_stops_it(self):
        listener = RtlTcpListener()
        listener._proc = mock.Mock(returncode=None, pid=1)
        listener._last_poll_at = listener._last_client_at = time.monotonic() - 10_000
        with mock.patch.object(netinfo, "process_tcp", return_value={"listening": True, "clients": []}), \
                mock.patch.object(lmod, "_IDLE_CHECK_SECS", 0.01), \
                mock.patch.object(listener, "_stop_locked", mock.AsyncMock()) as stop:
            await asyncio.wait_for(listener._idle_watchdog(), 2)
            stop.assert_awaited_once()


class BindRouteTests(unittest.TestCase):
    def test_bind_auth_persistence_validation_and_running_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            listener = RtlTcpListener()
            routes.init_routes(listener)
            app = FastAPI()
            app.include_router(routes.router)
            audit = mock.MagicMock()
            app.dependency_overrides[get_audit_writer] = lambda: audit
            jwt = JwtSessionService(secret="test-secret-" * 8, expiry_minutes=10, session_version=1)
            dependencies.init_auth(jwt)
            path = Path(tmp) / "local.yaml"
            initial = {"plugins": {"rtltcp": {"enabled": True, "port": 5555}}, "device": {"name": "kept"}}
            path.write_text(yaml.safe_dump(initial), "utf-8")
            try:
                with mock.patch("src.config._get_local_yaml_path", return_value=path), TestClient(app) as client:
                    viewer = {"Authorization": "Bearer " + jwt.issue("viewer", "viewer")}
                    admin = {"Authorization": "Bearer " + jwt.issue("admin", "admin")}
                    self.assertEqual(client.put("/api/rtltcp/bind", json={"bind": "all"}).status_code, 401)
                    self.assertEqual(client.put("/api/rtltcp/bind", headers=viewer, json={"bind": "all"}).status_code, 403)
                    self.assertEqual(client.put("/api/rtltcp/bind", headers=admin, json={"bind": "0.0.0.0"}).status_code, 422)
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)

                    res = client.put("/api/rtltcp/bind", headers=admin, json={"bind": "tailscale"})
                    self.assertEqual(res.status_code, 200, res.text)
                    self.assertEqual(res.json()["bind"], "tailscale")
                    initial["plugins"]["rtltcp"]["bind"] = "tailscale"
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    audit.timed_action.assert_called()

                    listener._proc = mock.Mock(returncode=None, pid=1)
                    with mock.patch.object(netinfo, "process_tcp", return_value={"listening": True, "clients": []}):
                        self.assertEqual(client.put("/api/rtltcp/bind", headers=admin, json={"bind": "all"}).status_code, 409)
                    self.assertEqual(listener.bind, "tailscale")
                    self.assertEqual(yaml.safe_load(path.read_text()), initial)
                    listener._proc = None

                    self.assertEqual(client.post("/api/rtltcp/start", headers=viewer).status_code, 403)
                    self.assertEqual(client.post("/api/rtltcp/stop").status_code, 401)
            finally:
                routes.reset_routes()
                dependencies.reset_auth()


if __name__ == "__main__":
    unittest.main()
