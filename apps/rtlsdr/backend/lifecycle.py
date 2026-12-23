"""Cancellation-safe teardown shared by the RTL-SDR receiver plugins.

Every receiver owns one child process (rtl_fm, rtl_433, rtl_tcp, rtl_power, ...) and holds the dongle in
src/audio/sdr_registry while that process runs. Stopping means three things, in order: cancel the reader
tasks, kill the process group and wait for it to exit, then release the dongle. The order matters -- the
dongle must stay reserved until the process is really gone, or the next receiver can open the device
while the old process still has it.

The hazard is cancellation. The teardown awaits ``proc.wait()``; if the task running it is cancelled
there -- an idle watchdog whose loop is closing, a Meshpoint shutdown, a superseding start -- the awaited
kill is abandoned with the process still alive. Worse, the listener has usually already cleared
``self._proc``, so a later stop sees nothing to kill and releases the dongle while the first process is
still holding it. That is the "a subsequent stop releases the reservation while the original process is
still alive" failure.

``run_to_completion`` closes the hazard: it runs a teardown coroutine to the end even when the awaiting
task is cancelled, and only re-raises the cancellation afterwards. Wrapping a whole stop sequence in it
makes the sequence atomic -- the process is always killed and the dongle always released before any
CancelledError is allowed to propagate. ``terminate_process_group`` is the one SIGTERM -> grace ->
SIGKILL -> wait recipe every receiver had copied, in one place. ``cancel_tasks`` cancels a receiver's
background tasks without cancelling the task doing the teardown.

Nothing here imports another plugin or Meshpoint core: it is a leaf module so any receiver can depend on
it cheaply.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from typing import Awaitable, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_GRACE_SECS = 3.0


async def run_to_completion(coro: Awaitable[T]) -> T:
    """Await *coro* to the end even if the current task is cancelled, then re-raise that cancellation.

    Use it to wrap a stop/cleanup sequence that must not be left half-done: whatever the coroutine does --
    killing a process, releasing the dongle -- finishes before a CancelledError reaches the caller. The
    cancellation is honoured, only deferred: if the task was cancelled while the coroutine ran, a
    CancelledError is raised once it is complete. Any exception the coroutine itself raises propagates
    unchanged.

    A cancellation that originates *inside* the coroutine is not swallowed; it propagates like any other
    outcome.
    """
    task = asyncio.ensure_future(coro)
    deferred: Optional[asyncio.CancelledError] = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as exc:
            if task.cancelled():
                # The teardown itself was cancelled (e.g. loop teardown), not just our wait. Honour it.
                raise
            # Our await was cancelled but the shielded teardown is still running. Remember the
            # cancellation and keep awaiting the teardown to completion.
            deferred = exc
    if deferred is not None:
        raise deferred
    return result


def cancel_tasks(*tasks: Optional[asyncio.Task]) -> None:
    """Cancel each task that is set and is not the task calling this (so a watchdog can stop itself)."""
    current = asyncio.current_task()
    for task in tasks:
        if task is not None and task is not current:
            task.cancel()


async def terminate_process_group(
    proc: Optional["asyncio.subprocess.Process"],
    *,
    grace_secs: float = DEFAULT_GRACE_SECS,
    log: logging.Logger = logger,
    label: str = "process",
) -> None:
    """Kill *proc*'s whole process group and wait for it to exit. Safe to call on None or an exited process.

    Sends SIGTERM to the group, waits up to *grace_secs*, then escalates to SIGKILL and waits without a
    timeout, because the dongle is not free until the process is reaped. The child must have been started
    with ``start_new_session=True`` so the group id is the child pid. A missing process (it already died,
    or we lack permission to signal it) is treated as gone.

    This does the killing only; it is not itself cancellation-proof. Wrap the stop that calls it in
    ``run_to_completion`` so an interrupted wait cannot orphan the process.
    """
    if proc is None or proc.returncode is not None:
        return
    _signal_group(proc, signal.SIGTERM, log, label)
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_secs)
        return
    except asyncio.TimeoutError:
        pass
    # rtl_tcp 2.0 catches SIGTERM and keeps running; SIGKILL cannot be caught, so it frees the dongle.
    _signal_group(proc, signal.SIGKILL, log, label)
    await proc.wait()


def _signal_group(proc: "asyncio.subprocess.Process", sig: int, log: logging.Logger, label: str) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except (ProcessLookupError, PermissionError):
        # Already gone, or not ours to signal: nothing to wait for beyond the reap below.
        pass
    except OSError as exc:
        log.warning("could not signal %s (pid %s): %s", label, proc.pid, exc)
