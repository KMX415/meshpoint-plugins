"""Unit tests for the shared cancellation-safe teardown helper, with fake processes, never hardware."""
import asyncio
import signal
import unittest
from unittest import mock

from apps.rtlsdr.backend import lifecycle


class FakeProc:
    """A stand-in for asyncio.subprocess.Process that dies only when sent one of *fatal*."""

    def __init__(self, *, fatal=(signal.SIGTERM, signal.SIGKILL), pid=4242):
        self.pid = pid
        self.returncode = None
        self._fatal = set(fatal)
        self._dead = asyncio.Event()
        self.signals = []

    def deliver(self, sig):
        self.signals.append(sig)
        if sig in self._fatal and self.returncode is None:
            self.returncode = -sig
            self._dead.set()

    async def wait(self):
        await self._dead.wait()
        return self.returncode


def _patch_signals(proc):
    """Route lifecycle's os.killpg/os.getpgid at *proc* so a signal reaches our fake."""
    return (
        mock.patch.object(lifecycle.os, "getpgid", return_value=proc.pid, create=True),
        mock.patch.object(lifecycle.os, "killpg", create=True,
                          side_effect=lambda pgid, sig: proc.deliver(sig)),
    )


class RunToCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_result_when_not_cancelled(self):
        async def work():
            await asyncio.sleep(0)
            return 7
        self.assertEqual(await lifecycle.run_to_completion(work()), 7)

    async def test_propagates_inner_exception(self):
        async def boom():
            raise ValueError("nope")
        with self.assertRaises(ValueError):
            await lifecycle.run_to_completion(boom())

    async def test_inner_cancellation_is_honoured(self):
        async def cancels_itself():
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await lifecycle.run_to_completion(cancels_itself())

    async def test_finishes_teardown_then_reraises_when_caller_cancelled(self):
        ran = []

        async def teardown():
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:  # must NOT be cancelled: shield protects it
                ran.append("cancelled")
                raise
            ran.append("done")

        async def stop():
            await lifecycle.run_to_completion(teardown())

        task = asyncio.ensure_future(stop())
        await asyncio.sleep(0.01)  # let it reach the sleep inside teardown
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(ran, ["done"])  # teardown completed despite the cancel


class TerminateProcessGroupTests(unittest.IsolatedAsyncioTestCase):
    async def test_none_is_a_noop(self):
        await lifecycle.terminate_process_group(None)  # must not raise

    async def test_already_exited_is_a_noop(self):
        proc = FakeProc()
        proc.returncode = 0
        getpgid, killpg = _patch_signals(proc)
        with getpgid, killpg:
            await lifecycle.terminate_process_group(proc)
        self.assertEqual(proc.signals, [])  # nothing signalled

    async def test_sigterm_is_enough(self):
        proc = FakeProc(fatal=(signal.SIGTERM, signal.SIGKILL))
        getpgid, killpg = _patch_signals(proc)
        with getpgid, killpg:
            await lifecycle.terminate_process_group(proc, grace_secs=0.5)
        self.assertEqual(proc.signals, [signal.SIGTERM])
        self.assertIsNotNone(proc.returncode)

    async def test_escalates_to_sigkill(self):
        proc = FakeProc(fatal=(signal.SIGKILL,))  # ignores SIGTERM, like rtl_tcp 2.0
        getpgid, killpg = _patch_signals(proc)
        with getpgid, killpg:
            await lifecycle.terminate_process_group(proc, grace_secs=0.05)
        self.assertEqual(proc.signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertIsNotNone(proc.returncode)


class CancelTasksTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancels_others_but_not_the_caller(self):
        async def forever():
            await asyncio.Event().wait()

        other = asyncio.ensure_future(forever())
        await asyncio.sleep(0)
        caller_saw_itself_cancelled = []

        async def caller():
            lifecycle.cancel_tasks(other, asyncio.current_task())
            try:
                await asyncio.sleep(0.02)
            except asyncio.CancelledError:
                caller_saw_itself_cancelled.append(True)
                raise

        await asyncio.ensure_future(caller())
        await asyncio.sleep(0)
        self.assertTrue(other.cancelled())
        self.assertEqual(caller_saw_itself_cancelled, [])


class StopSequenceRegressionTests(unittest.IsolatedAsyncioTestCase):
    """The bug KMX415 found: cancelling a stop must not orphan the process or release early."""

    async def test_cancelled_stop_still_kills_process_and_releases_after(self):
        proc = FakeProc(fatal=(signal.SIGKILL,))  # survives SIGTERM, so terminate must wait out the grace
        released = []

        async def teardown():
            # Mirrors a listener stop: the ref is cleared, the process is killed, THEN the dongle frees.
            await lifecycle.terminate_process_group(proc, grace_secs=0.05)
            released.append("released")

        async def stop():
            await lifecycle.run_to_completion(teardown())

        getpgid, killpg = _patch_signals(proc)
        with getpgid, killpg:
            task = asyncio.ensure_future(stop())
            await asyncio.sleep(0.01)  # reach the grace wait with SIGTERM already sent
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        # Cancellation did not leave the process alive, and release ran before it surfaced.
        self.assertIsNotNone(proc.returncode)
        self.assertEqual(proc.signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertEqual(released, ["released"])


if __name__ == "__main__":
    unittest.main()
