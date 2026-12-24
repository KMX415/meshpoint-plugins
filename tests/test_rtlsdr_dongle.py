"""USB reset of the shared dongle, against a fake sysfs, fake ioctls and a fake rtl_sdr."""
import errno
import importlib
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.audio import sdr_registry

dongle = importlib.import_module("apps.rtlsdr.backend.dongle")


class DongleTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdr_registry._owner = None
        self.addCleanup(setattr, sdr_registry, "_owner", None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.sysfs, self.dev, self.bin = (self.tmp / d for d in ("sysfs", "dev", "bin"))
        for folder in (self.sysfs, self.dev, self.bin):
            folder.mkdir()
        find = dongle.find_dongles
        self.patch(dongle, "find_dongles", lambda: find(str(self.sysfs)))
        self.patch(dongle, "DEV_USB", str(self.dev))
        self.patch(dongle, "RETURN_WAIT_S", 0.3)
        self.patch(dongle.time, "sleep", lambda s: None)
        self.patch(dongle, "CHECK_TIMEOUT_S", 0.5)
        patcher = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ioctl = mock.Mock(return_value=0)
        self.patch(dongle, "fcntl", mock.Mock(ioctl=self.ioctl))
        self.manager = dongle.DongleManager()

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def plug(self, port="1-1.2", usb_id="0bda:2838", devnum=4):
        folder = self.sysfs / port
        folder.mkdir(exist_ok=True)
        vendor, product = usb_id.split(":")
        for key, value in {"idVendor": vendor, "idProduct": product, "busnum": "1", "devnum": str(devnum),
                           "manufacturer": "RTLSDRBlog", "product": "Blog V4", "serial": "00000001"}.items():
            (folder / key).write_text(value + "\n")
        node = self.dev / "001" / ("%03d" % devnum)
        node.parent.mkdir(exist_ok=True)
        node.touch()
        return node

    def rtl_sdr(self, script):
        exe = self.bin / "rtl_sdr"
        exe.write_text("#!/bin/sh\n" + script)
        exe.chmod(0o755)

    def reset(self, port="1-1.2"):
        self.manager.begin_reset(port)
        self.manager._thread.join(5)
        self.assertFalse(self.manager._thread.is_alive())
        self.assertIsNone(sdr_registry.current_owner())
        status = self.manager.status()
        self.assertEqual(status["state"], "idle")
        return status["last_reset"]


class ResetTests(DongleTestCase):
    def test_reset_then_samples_is_success(self):
        self.plug()
        self.rtl_sdr("/usr/bin/head -c 2048000 /dev/zero\n")
        result = self.reset()
        self.assertTrue(result["ok"], result)
        self.assertIn("sending samples", result["message"])
        self.assertEqual([c.args[1] for c in self.ioctl.call_args_list],
                         [dongle.USBDEVFS_CLAIMINTERFACE, dongle.USBDEVFS_RESET, dongle.USBDEVFS_RELEASEINTERFACE])

    def test_dongle_that_opens_but_stays_silent_is_a_failure(self):
        self.plug()
        self.rtl_sdr("exec /usr/bin/sleep 30\n")
        result = self.reset()
        self.assertFalse(result["ok"])
        self.assertIn("still not sending", result["message"])

    def test_dongle_that_does_not_come_back(self):
        self.plug()

        def vanish(fd, request, arg):
            if request == dongle.USBDEVFS_RESET:
                (self.sysfs / "1-1.2" / "idVendor").unlink()

        self.ioctl.side_effect = vanish
        result = self.reset()
        self.assertFalse(result["ok"])
        self.assertIn("did not come back", result["message"])

    def test_new_device_number_after_reset_is_accepted(self):
        self.plug(devnum=4)
        self.rtl_sdr("/usr/bin/head -c 2048000 /dev/zero\n")
        self.ioctl.side_effect = lambda fd, request, arg: (
            self.plug(devnum=9) if request == dongle.USBDEVFS_RESET else 0) and 0
        self.assertTrue(self.reset()["ok"])

    def test_a_different_dongle_on_the_same_port_is_not_mistaken_for_recovery(self):
        self.plug(usb_id="0bda:2838", devnum=4)
        self.rtl_sdr("/usr/bin/head -c 2048000 /dev/zero\n")

        def swap(fd, request, arg):
            if request == dongle.USBDEVFS_RESET:          # a different model reappears on the same port
                self.plug(usb_id="1d19:1101", devnum=9)
            return 0
        self.ioctl.side_effect = swap
        result = self.reset()
        self.assertFalse(result["ok"])
        self.assertIn("different dongle", result["message"])

    def test_check_does_not_start_after_shutdown(self):
        self.plug()
        self.rtl_sdr("/usr/bin/head -c 2048000 /dev/zero\n")
        self.manager._stopping = True                     # a stop arrived before the sample check
        ok, message = self.manager._check_samples()
        self.assertFalse(ok)
        self.assertIn("shutting down", message)
        self.assertIsNone(self.manager._proc)

    def test_dongle_used_outside_meshpoint_is_not_reset(self):
        self.plug()
        self.ioctl.side_effect = OSError(errno.EBUSY, "Device or resource busy")
        result = self.reset()
        self.assertFalse(result["ok"])
        self.assertIn("Another program", result["message"])
        self.assertEqual(self.ioctl.call_count, 1)

    def test_errors_are_explained_and_release_the_dongle(self):
        self.plug()
        # claim ok, reset fails; the release in the finally still runs (and is allowed to fail)
        self.ioctl.side_effect = [0, OSError(errno.ENODEV, "No such device"), 0]
        self.assertIn("did not answer", self.reset()["message"])
        with mock.patch.object(dongle.os, "open", side_effect=PermissionError()):
            self.assertIn("udev", self.reset()["message"])
        with mock.patch.object(dongle, "usb_reset", side_effect=ValueError("bug")), self.assertLogs(level="ERROR"):
            self.assertFalse(self.reset()["ok"])

    def test_untested_reset_says_so(self):
        self.plug()
        self.assertIn("rtl_sdr is not installed", self.reset()["message"])
        self.plug("1-1.3", devnum=5)
        self.assertIn("several dongles", self.reset()["message"])

    def test_only_a_plugged_in_rtl_sdr_can_be_named(self):
        self.plug("1-1.4", usb_id="0951:1666")
        for name in ("1-1.4", "1-9", "../../etc"):
            with self.assertRaises(LookupError):
                self.manager.begin_reset(name)
        self.ioctl.assert_not_called()

    def test_running_receiver_is_never_interrupted(self):
        self.plug()
        sdr_registry.claim("adsb")
        with self.assertRaises(RuntimeError):
            self.manager.begin_reset("1-1.2")
        self.ioctl.assert_not_called()
        self.assertEqual(sdr_registry.current_owner(), "adsb")

    async def test_slow_reset_keeps_the_dongle_reserved_without_blocking(self):
        self.plug()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.ioctl.side_effect = lambda fd, request, arg: gate.wait(5) and 0 if request == dongle.USBDEVFS_RESET else 0
        self.manager.begin_reset("1-1.2")           # returns while the reset hangs
        self.assertEqual(self.manager.status()["state"], "resetting")
        with self.assertRaises(RuntimeError):
            sdr_registry.claim("radio")
        with self.assertRaises(RuntimeError):
            self.manager.begin_reset("1-1.2")
        self.assertTrue(self.manager._thread.daemon)
        await self.manager.stop()                   # shutdown does not wait for it
        gate.set()
        self.manager._thread.join(5)
        self.assertIsNone(sdr_registry.current_owner())


class RouteTests(DongleTestCase):
    def client(self, role="admin"):
        from types import SimpleNamespace

        from fastapi import FastAPI, HTTPException
        from fastapi.testclient import TestClient
        from src.api.audit.dependencies import get_audit_writer
        from src.api.auth.dependencies import optional_auth, require_admin

        routes = importlib.import_module("apps.rtlsdr.backend.routes")
        routes.init_routes(self.manager)
        self.addCleanup(routes.init_routes, None)

        def admin():
            if role != "admin":
                raise HTTPException(403)
            return SimpleNamespace(subject="tester", role="admin")

        def present():
            return SimpleNamespace(subject="tester", role=role) if role else None

        app = FastAPI()
        app.include_router(routes.router)
        app.dependency_overrides[require_admin] = admin
        app.dependency_overrides[optional_auth] = present
        app.dependency_overrides[get_audit_writer] = lambda: mock.MagicMock()
        return TestClient(app)

    def test_status_and_reset(self):
        self.plug()
        self.rtl_sdr("/usr/bin/head -c 2048000 /dev/zero\n")
        client = self.client()
        body = client.get("/api/rtlsdr/dongle").json()
        self.assertEqual(body["dongles"], [{"id": "1-1.2", "name": "RTLSDRBlog Blog V4", "serial": "00000001"}])
        self.assertEqual(client.post("/api/rtlsdr/dongle/reset", json={"dongle": "1-1.2"}).status_code, 202)
        self.manager._thread.join(5)
        self.assertTrue(client.get("/api/rtlsdr/dongle").json()["last_reset"]["ok"])

    def test_identifiers_are_admin_only(self):
        self.plug()
        admin = self.client().get("/api/rtlsdr/dongle").json()["dongles"]
        self.assertEqual(admin, [{"id": "1-1.2", "name": "RTLSDRBlog Blog V4", "serial": "00000001"}])
        for role in ("viewer", None):
            dongles = self.client(role).get("/api/rtlsdr/dongle").json()["dongles"]
            self.assertEqual(dongles, [{"name": "RTLSDRBlog Blog V4"}])   # no port path, no serial

    def test_refusals(self):
        self.plug()
        self.assertEqual(self.client("viewer").post("/api/rtlsdr/dongle/reset", json={"dongle": "1-1.2"}).status_code, 403)
        client = self.client()
        self.assertEqual(client.post("/api/rtlsdr/dongle/reset", json={"dongle": "9-9"}).status_code, 404)
        sdr_registry.claim("adsb")
        response = client.post("/api/rtlsdr/dongle/reset", json={"dongle": "1-1.2"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("adsb", response.json()["detail"])
        self.ioctl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
