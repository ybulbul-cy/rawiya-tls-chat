"""One client connection: state machine, reader, bounded writer queue, heartbeat.

States: CONNECTED -> HELLO_PENDING -> ACTIVE -> CLOSING -> CLOSED.
"""

from __future__ import annotations

import asyncio
import collections
import enum
import hashlib
import secrets
import ssl
import time
from typing import TYPE_CHECKING, Any

from . import protocol as p
from .logging import EventLog

if TYPE_CHECKING:  # pragma: no cover
    from .room import Room


class State(enum.Enum):
    CONNECTED = "CONNECTED"
    HELLO_PENDING = "HELLO_PENDING"
    ACTIVE = "ACTIVE"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


_CLOSE = object()  # writer-queue sentinel: flush what is queued, then stop


class TokenBucket:
    def __init__(self, rate: float, burst: int, clock=time.monotonic) -> None:
        self.rate = rate
        self.capacity = float(burst)
        self.tokens = float(burst)
        self._clock = clock
        self._last = clock()

    def take(self) -> bool:
        now = self._clock()
        self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
        self._last = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class DedupWindow:
    """Last N client_msg_ids of one session -> (text digest, server_seq)."""

    def __init__(self, size: int) -> None:
        self._size = size
        self._items: collections.OrderedDict[str, tuple[bytes, int]] = collections.OrderedDict()

    @staticmethod
    def digest(text: str) -> bytes:
        return hashlib.sha256(text.encode("utf-8")).digest()

    def lookup(self, msg_id: str) -> tuple[bytes, int] | None:
        return self._items.get(msg_id)

    def remember(self, msg_id: str, text: str, seq: int) -> None:
        self._items[msg_id] = (self.digest(text), seq)
        while len(self._items) > self._size:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


class Session:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        room: "Room",
        limits: p.Limits,
        log: EventLog,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.room = room
        self.limits = limits
        self.log = log
        self.session_id = secrets.token_urlsafe(16)
        self.log_id = self.session_id[:8]
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if isinstance(peer, tuple) and len(peer) >= 2 else "unknown"
        self.nickname: str | None = None
        self.state = State.CONNECTED
        self.close_reason: str | None = None
        self._graceful = True
        self._out: asyncio.Queue = asyncio.Queue(maxsize=limits.output_queue)
        self._closed_evt = asyncio.Event()
        self._last_rx = time.monotonic()
        self._pending_ping: str | None = None
        self._bucket = TokenBucket(limits.chat_rate_per_s, limits.chat_burst)
        self._dedup = DedupWindow(limits.dedup_window)
        self._abuse: collections.deque[float] = collections.deque()
        self._tasks: list[asyncio.Task] = []

    # -- output -------------------------------------------------------------
    def send_frame(self, frame: bytes) -> bool:
        """Queue a frame without waiting. A full queue means a slow reader: close it."""
        if self.state in (State.CLOSING, State.CLOSED):
            return False
        try:
            self._out.put_nowait(frame)
            return True
        except asyncio.QueueFull:
            self.log.event("slow_reader", "warning", session=self.log_id, queue=self.limits.output_queue)
            self.request_close("slow_reader", graceful=False)
            return False

    def send(self, message: dict[str, Any]) -> bool:
        return self.send_frame(p.encode_frame(message))

    def request_close(self, reason: str, graceful: bool = True, error: p.ProtocolError | None = None) -> None:
        if self.state in (State.CLOSING, State.CLOSED):
            return
        if error is not None:
            self.send(p.error_msg(error.code, error.message, True))
            if self.state in (State.CLOSING, State.CLOSED):
                return  # the queue was full: already closing without a flush
        self.state = State.CLOSING
        self.close_reason = reason
        if graceful:
            try:
                self._out.put_nowait(_CLOSE)
            except asyncio.QueueFull:
                graceful = False
        self._graceful = graceful
        self._closed_evt.set()

    # -- lifecycle ------------------------------------------------------------
    async def run(self) -> None:
        self.log.event("connect", session=self.log_id, peer=self.peer)
        self.state = State.HELLO_PENDING
        writer_task = asyncio.create_task(self._write_loop(), name=f"w-{self.log_id}")
        reader_task = asyncio.create_task(self._read_loop(), name=f"r-{self.log_id}")
        self._tasks = [writer_task, reader_task]
        try:
            await self._closed_evt.wait()
        finally:
            await self._teardown(writer_task, reader_task)

    async def _teardown(self, writer_task: asyncio.Task, reader_task: asyncio.Task) -> None:
        if self.state is not State.CLOSING:
            self.state = State.CLOSING
        others = [t for t in self._tasks if t not in (writer_task,)]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        if self.room.release(self):
            self.log.event("leave", session=self.log_id)
        if self._graceful:
            try:
                await asyncio.wait_for(asyncio.shield(writer_task), self.limits.close_timeout)
            except (TimeoutError, asyncio.CancelledError):
                pass
        writer_task.cancel()
        await asyncio.gather(writer_task, return_exceptions=True)
        transport = self.writer.transport
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), self.limits.close_timeout)
        except (TimeoutError, OSError, ssl.SSLError, asyncio.CancelledError):
            transport.abort()
        except Exception:  # pragma: no cover - defensive
            transport.abort()
        self.state = State.CLOSED
        self.log.event("disconnect", session=self.log_id, reason=self.close_reason or "closed")

    async def _write_loop(self) -> None:
        try:
            while True:
                item = await self._out.get()
                if item is _CLOSE:
                    return
                self.writer.write(item)
                await asyncio.wait_for(self.writer.drain(), self.limits.write_timeout)
        except TimeoutError:
            self.log.event("write_timeout", "warning", session=self.log_id)
            self.request_close("write_timeout", graceful=False)
        except (ConnectionError, OSError, ssl.SSLError):
            self.request_close("connection_lost", graceful=False)

    async def _read_loop(self) -> None:
        try:
            await self._hello_phase()
            if self.state is State.ACTIVE:
                hb = asyncio.create_task(self._heartbeat(), name=f"h-{self.log_id}")
                self._tasks.append(hb)
                await self._active_phase()
        except p.ProtocolError as exc:
            self.log.event("protocol_error", "warning", session=self.log_id, code=exc.code, fatal=True)
            self.request_close(f"protocol_error:{exc.code}", graceful=True, error=exc)
        except (ConnectionError, OSError, ssl.SSLError, asyncio.IncompleteReadError):
            self.request_close("connection_lost", graceful=False)

    async def _next_message(self, timeout: float | None) -> dict[str, Any] | None:
        coro = p.read_frame(self.reader, self.limits.frame_read_timeout, self.limits.max_frame)
        payload = await (asyncio.wait_for(coro, timeout) if timeout is not None else coro)
        if payload is None:
            return None
        self._last_rx = time.monotonic()
        return p.parse_payload(payload)

    async def _hello_phase(self) -> None:
        deadline = time.monotonic() + self.limits.hello_timeout
        while self.state is State.HELLO_PENDING:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise p.ProtocolError(p.HELLO_TIMEOUT, "HELLO not received in time", fatal=True)
            try:
                obj = await self._next_message(remaining)
            except TimeoutError:
                raise p.ProtocolError(p.HELLO_TIMEOUT, "HELLO not received in time", fatal=True) from None
            if obj is None:
                self.request_close("eof_before_hello", graceful=False)
                return
            try:
                p.validate_client_message(obj)
                if obj["type"] == "PING":
                    self.send(p.msg("PONG", nonce=obj["nonce"]))
                    continue
                if obj["type"] == "QUIT":
                    self.request_close("quit", graceful=True)
                    return
                if obj["type"] != "HELLO":
                    raise p.ProtocolError(p.INVALID_MESSAGE, "send HELLO before anything else", fatal=False)
                self._greet(obj["nickname"])
            except p.ProtocolError as exc:
                self._soft_error(exc)

    def _greet(self, nickname: str) -> None:
        if p.is_reserved_nickname(nickname):
            raise p.ProtocolError(p.INVALID_MESSAGE, "that nickname is reserved", fatal=False)
        if not self.room.claim(self, nickname):
            raise p.ProtocolError(p.NICK_IN_USE, "nickname already in use", fatal=False)
        self.state = State.ACTIVE
        self.send(p.msg("WELCOME", session_id=self.session_id, nickname=nickname, server_time=p.utc_now()))
        self.room.announce_join(self)
        self.log.event("join", session=self.log_id, nickname=nickname)

    async def _active_phase(self) -> None:
        while self.state is State.ACTIVE:
            obj = await self._next_message(None)
            if obj is None:
                self.request_close("eof", graceful=False)
                return
            try:
                self._handle_active(p.validate_client_message(obj))
            except p.ProtocolError as exc:
                if exc.fatal:
                    raise
                self._soft_error(exc)
            # Yield after every message: buffered frames would otherwise be handled back to back
            # and starve the writer tasks, making a fast sender look like a slow reader.
            await asyncio.sleep(0)

    def _handle_active(self, obj: dict[str, Any]) -> None:
        mtype = obj["type"]
        if mtype == "CHAT":
            self._handle_chat(obj["client_msg_id"], obj["text"])
        elif mtype == "USERS":
            self.send(p.msg("USERS_RESULT", request_id=obj["request_id"], nicknames=self.room.nicknames()))
        elif mtype == "PING":
            self.send(p.msg("PONG", nonce=obj["nonce"]))
        elif mtype == "PONG":
            if self._pending_ping is not None and secrets.compare_digest(obj["nonce"], self._pending_ping):
                self._pending_ping = None
        elif mtype == "QUIT":
            self.request_close("quit", graceful=True)
        elif mtype == "HELLO":
            raise p.ProtocolError(p.INVALID_MESSAGE, "HELLO already accepted", fatal=False)

    def _handle_chat(self, msg_id: str, text: str) -> None:
        if not self._bucket.take():
            self.log.event("rate_limited", "warning", session=self.log_id)
            raise p.ProtocolError(p.RATE_LIMIT, "too many messages; slow down", fatal=False)
        seen = self._dedup.lookup(msg_id)
        if seen is not None:
            digest, seq = seen
            if digest == DedupWindow.digest(text):
                self.send(p.msg("ACK", client_msg_id=msg_id, server_seq=seq))  # ACK again, no re-broadcast
                return
            raise p.ProtocolError(p.INVALID_MESSAGE, "client_msg_id reused with different text", fatal=False)
        seq = self.room.publish_chat(self, msg_id, text)
        self._dedup.remember(msg_id, text, seq)

    def _soft_error(self, exc: p.ProtocolError) -> None:
        """Answer a non-fatal error; repeated abuse in a short window becomes fatal."""
        now = time.monotonic()
        self._abuse.append(now)
        while self._abuse and now - self._abuse[0] > self.limits.abuse_window:
            self._abuse.popleft()
        if len(self._abuse) >= self.limits.abuse_threshold:
            self.log.event("abuse_disconnect", "warning", session=self.log_id, code=exc.code)
            raise p.ProtocolError(exc.code, "too many errors; disconnecting", fatal=True)
        self.log.event("client_error", "info", session=self.log_id, code=exc.code)
        self.send(p.error_msg(exc.code, exc.message, False))

    async def _heartbeat(self) -> None:
        lim = self.limits
        while self.state is State.ACTIVE:
            idle = time.monotonic() - self._last_rx
            if idle < lim.idle_before_ping:
                await asyncio.sleep(lim.idle_before_ping - idle)
                continue
            nonce = secrets.token_urlsafe(12)
            self._pending_ping = nonce
            self.send(p.msg("PING", nonce=nonce))
            await asyncio.sleep(lim.pong_timeout)
            if self._pending_ping == nonce and self.state is State.ACTIVE:
                self.log.event("heartbeat_timeout", "warning", session=self.log_id)
                self.request_close("heartbeat_timeout", graceful=False)
                return
