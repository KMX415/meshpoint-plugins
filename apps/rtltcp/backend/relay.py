"""The relay between rtl_tcp and the outside world.

rtl_tcp streams to exactly one client, so to show a waterfall of what it serves the plugin must be that
client. rtl_tcp listens privately on 127.0.0.1; this relay connects to it, and itself listens on the
address the user chose (this device / Tailscale / local network). It:

- passes one outside client's 5-byte commands up to rtl_tcp and the I/Q stream down to it, like rtl_tcp
  itself would (one client at a time; extra connections are closed);
- reads the frequency and sample-rate commands, so the plugin knows the current tuning;
- takes short I/Q snapshots for the tab's waterfall (the FFT runs in the browser) while someone is
  watching, whether or not an outside client is connected;
- drops a client's bias-tee command on dongles without a switchable bias tee (GPIO 0 may be wired to
  something else there);
- never lets a slow client stall the stream: past a buffer limit, data for that client is dropped
  (counted) instead of queued, as rtl_tcp does;
- handles the stream in whole I/Q pairs only: TCP reads can end halfway through a pair, so the odd byte
  is held for the next read. A drop, a new client or a snapshot therefore never swaps I and Q.

rtl_tcp protocol: on connect the server sends a 12-byte header (b"RTL0", tuner type, gain count, all
big-endian); the client sends commands of 1 byte code + 4 bytes big-endian value; the server streams
interleaved unsigned 8-bit I/Q.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import struct
import time
from collections import deque
from typing import Callable, Optional

logger = logging.getLogger(__name__)

HEADER_LEN = 12
CMD_LEN = 5
CMD_SET_FREQ = 0x01
CMD_SET_SAMPLE_RATE = 0x02
CMD_SET_BIAS_TEE = 0x0E

SNAPSHOT_SAMPLES = 4096          # 4 x 1024-point FFTs averaged per waterfall row in the browser
SNAPSHOT_BYTES = SNAPSHOT_SAMPLES * 2
SNAPSHOTS_PER_SEC = 8
VIEWER_TIMEOUT_SECS = 5.0        # stop sampling when the tab stops asking
RETUNE_HOLD_SECS = 0.3           # data already in flight after a retune still belongs to the old tuning
MAX_CLIENT_BUFFER = 4 * 1024 * 1024
_KEEP_SNAPSHOTS = 32
_READ_SIZE = 65536


class IqRelay:
    def __init__(self, center_hz: int, sample_rate: int, allow_bias_command: bool,
                 on_lost: Optional[Callable[[str], None]] = None) -> None:
        self.center_hz = int(center_hz)
        self.sample_rate = int(sample_rate)
        self.allow_bias_command = allow_bias_command
        self.client_bias_on: Optional[bool] = None   # last antenna-power state a client asked for, if any
        self.session = time.monotonic_ns()           # identifies this run's waterfall sequence
        self._on_lost = on_lost
        self.header = b""
        self.client: Optional[dict] = None          # {"address", "since"} of the connected outside client
        self.stats = {"bytes_in": 0, "bytes_to_client": 0, "dropped_bytes": 0, "rejected_clients": 0,
                      "blocked_bias_commands": 0}
        self._up_reader: Optional[asyncio.StreamReader] = None
        self._up_writer: Optional[asyncio.StreamWriter] = None
        self._client_writer: Optional[asyncio.StreamWriter] = None
        self._server: Optional[asyncio.base_events.Server] = None
        self._pump_task: Optional[asyncio.Task] = None
        self._closing = False
        # waterfall sampling
        self._viewer_at = 0.0
        self._next_snap_at = 0.0
        self._hold_until = 0.0
        self._collect: Optional[bytearray] = None
        self._collect_meta: tuple = (0, 0)
        self._snapshots: deque = deque(maxlen=_KEEP_SNAPSHOTS)
        self._seq = 0

    # -- lifecycle -------------------------------------------------------------------------

    async def start(self, upstream_port: int, bind_address: str, port: int, connect_timeout: float = 5.0) -> None:
        """Connect to rtl_tcp on 127.0.0.1:*upstream_port* and listen on *bind_address*:*port*."""
        deadline = time.monotonic() + connect_timeout
        while True:
            try:
                self._up_reader, self._up_writer = await asyncio.open_connection("127.0.0.1", upstream_port)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("could not connect to rtl_tcp on 127.0.0.1:%d" % upstream_port)
                await asyncio.sleep(0.2)
        try:
            self.header = await asyncio.wait_for(self._up_reader.readexactly(HEADER_LEN), connect_timeout)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
            raise RuntimeError("rtl_tcp sent no header") from exc
        if not self.header.startswith(b"RTL0"):
            raise RuntimeError("unexpected rtl_tcp header %r" % self.header[:4])
        try:
            self._server = await asyncio.start_server(self._on_client, bind_address, port, reuse_address=True)
        except OSError as exc:
            raise RuntimeError("could not listen on %s:%d: %s" % (bind_address, port, exc.strerror or exc)) from exc
        self._pump_task = asyncio.get_running_loop().create_task(self._pump())

    async def close(self) -> None:
        self._closing = True
        if self._server is not None:
            self._server.close()
        for writer in (self._client_writer, self._up_writer):
            if writer is not None:
                writer.close()
        if self._pump_task is not None and self._pump_task is not asyncio.current_task():
            self._pump_task.cancel()
            await asyncio.gather(self._pump_task, return_exceptions=True)
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass
        self._server = self._client_writer = self._up_writer = None
        self.client = None

    @property
    def serving(self) -> bool:
        return self._server is not None and self._server.is_serving()

    # -- waterfall -------------------------------------------------------------------------

    def snapshots_since(self, seq: int) -> list:
        """I/Q snapshots newer than *seq*; asking also keeps sampling on for a few seconds."""
        self._viewer_at = time.monotonic()
        return [{"seq": s, "t": t, "center_hz": c, "sample_rate": r, "iq": base64.b64encode(d).decode()}
                for s, t, c, r, d in self._snapshots if s > seq]

    def _sample(self, data: bytes, now: float) -> None:
        """*data* is whole I/Q pairs (see ``_pump``), so every snapshot starts on an I byte."""
        if now - self._viewer_at > VIEWER_TIMEOUT_SECS:
            self._collect = None
            return
        if self._collect is None:
            if now < self._next_snap_at or now < self._hold_until:
                return
            self._collect = bytearray(data[:SNAPSHOT_BYTES])
            self._collect_meta = (self.center_hz, self.sample_rate)
        else:
            self._collect += data[:SNAPSHOT_BYTES - len(self._collect)]
        if len(self._collect) >= SNAPSHOT_BYTES:
            self._seq += 1
            center, rate = self._collect_meta
            self._snapshots.append((self._seq, time.time(), center, rate, bytes(self._collect)))
            self._collect = None
            self._next_snap_at = now + 1.0 / SNAPSHOTS_PER_SEC

    # -- data paths ------------------------------------------------------------------------

    async def _pump(self) -> None:
        reason = "rtl_tcp closed the connection"
        odd = b""                              # an I byte whose Q byte has not arrived yet
        try:
            while True:
                data = await self._up_reader.read(_READ_SIZE)
                if not data:
                    break
                self.stats["bytes_in"] += len(data)
                data = odd + data
                odd = data[len(data) & ~1:]
                data = data[:len(data) & ~1]
                if not data:
                    continue
                writer = self._client_writer
                if writer is not None and not writer.is_closing():
                    if writer.transport.get_write_buffer_size() < MAX_CLIENT_BUFFER:
                        writer.write(data)
                        self.stats["bytes_to_client"] += len(data)
                    else:
                        self.stats["dropped_bytes"] += len(data)
                self._sample(data, time.monotonic())
        except asyncio.CancelledError:
            return
        except OSError as exc:
            reason = "rtl_tcp connection failed: %s" % exc
        if not self._closing and self._on_lost is not None:
            self._on_lost(reason)

    def _retuned(self) -> None:
        self._collect = None
        self._hold_until = time.monotonic() + RETUNE_HOLD_SECS

    def handle_command(self, cmd: bytes) -> bool:
        """Apply one client command; returns False if it was blocked (not forwarded)."""
        code, value = struct.unpack(">BI", cmd)
        if code == CMD_SET_BIAS_TEE:
            if not self.allow_bias_command:
                self.stats["blocked_bias_commands"] += 1
                logger.warning("rtltcp: blocked a client's bias-tee command "
                               "(antenna power is not enabled for this dongle)")
                return False
            self.client_bias_on = value != 0
        if code == CMD_SET_FREQ and value != self.center_hz:
            self.center_hz = value
            self._retuned()
        elif code == CMD_SET_SAMPLE_RATE and value != self.sample_rate:
            self.sample_rate = value
            self._retuned()
        if self._up_writer is not None:
            self._up_writer.write(cmd)
        return True

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("?", 0)
        address = "%s:%s" % (peer[0], peer[1])
        if self._client_writer is not None or self._closing:
            self.stats["rejected_clients"] += 1
            logger.info("rtltcp: refused %s (one client at a time)", address)
            await self._close_client(writer)
            return
        self._client_writer = writer
        self.client = {"address": address, "since": time.time()}
        logger.info("rtltcp: client connected from %s", address)
        try:
            writer.write(self.header)
            while True:
                self.handle_command(await reader.readexactly(CMD_LEN))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if self._client_writer is writer:
                self._client_writer = None
                self.client = None
                logger.info("rtltcp: client disconnected (%s)", address)
            await self._close_client(writer)

    @staticmethod
    async def _close_client(writer: asyncio.StreamWriter) -> None:
        """Close and wait, so a reset connection's error is collected instead of logged by asyncio."""
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 2.0)
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
