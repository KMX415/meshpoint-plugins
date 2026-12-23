"""Receiver lifecycle regressions using fake processes, never radio hardware.

Every receiver routes its teardown through apps/rtlsdr/backend/lifecycle.py, so the process kill is
patched there (lifecycle.os) rather than on each listener module.
"""
import asyncio
import importlib
import signal
import unittest
from unittest import mock

from apps.rtlsdr.backend import lifecycle
from src.audio import sdr_registry

NAMES = ('adsb', 'acars', 'dab', 'p2000', 'pagers', 'pocsag', 'rtl433', 'radio')


def _listener(name):
    module = importlib.import_module(f'apps.{name}.backend.listener')
    cls = next(v for k, v in vars(module).items()
               if k.endswith('Listener') and isinstance(v, type))
    return cls()


def _patch_kill():
    return (mock.patch.object(lifecycle.os, 'getpgid', return_value=1, create=True),
            mock.patch.object(lifecycle.os, 'killpg', create=True))


class _BlockingProc:
    """A process whose wait() returns only once finish() is called, so a test can hold a stop in its
    grace wait and cancel it there."""

    def __init__(self):
        self.returncode = None
        self.pid = 99999
        self._dead = asyncio.Event()

    def finish(self):
        self._dead.set()

    async def wait(self):
        await self._dead.wait()
        if self.returncode is None:
            self.returncode = -signal.SIGTERM
        return self.returncode


class IdleShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_watchdog_can_finish_shutdown_and_release_dongle(self):
        for name in NAMES:
            with self.subTest(plugin=name):
                listener = _listener(name)
                proc = mock.Mock(returncode=None, pid=99999)
                proc.wait = mock.AsyncMock()
                listener._proc = proc
                sdr_registry._owner = name

                async def idle_stop():
                    listener._idle_task = asyncio.current_task()
                    await listener._stop_locked()

                getpgid, killpg = _patch_kill()
                with getpgid, killpg:
                    task = asyncio.create_task(idle_stop())
                    await task
                self.assertFalse(task.cancelled())
                proc.wait.assert_awaited()
                self.assertIsNone(sdr_registry.current_owner())
                self.assertIsNone(listener._proc)

    def tearDown(self):
        sdr_registry._owner = None


class CancelledStopTests(unittest.IsolatedAsyncioTestCase):
    """A stop cancelled while it waits on the process must still reap it and release the dongle, so a
    later stop never frees the dongle while the original process is still alive."""

    async def test_cancelled_stop_still_reaps_and_releases(self):
        for name in NAMES:
            with self.subTest(plugin=name):
                listener = _listener(name)
                proc = _BlockingProc()
                listener._proc = proc
                sdr_registry._owner = name

                getpgid, killpg = _patch_kill()
                with getpgid, killpg:
                    task = asyncio.create_task(listener._stop_locked())
                    await asyncio.sleep(0.02)   # reach the grace wait with the handle already detached
                    self.assertIsNone(listener._proc)  # handle detached synchronously, before any await
                    task.cancel()
                    await asyncio.sleep(0)      # let the cancellation reach (and be deferred by) the stop
                    proc.finish()               # now let the process exit
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                # Despite the cancel: the process was reaped, and the dongle was freed only afterwards.
                self.assertIsNotNone(proc.returncode)
                self.assertIsNone(sdr_registry.current_owner())

    def tearDown(self):
        sdr_registry._owner = None


if __name__ == '__main__':
    unittest.main()
