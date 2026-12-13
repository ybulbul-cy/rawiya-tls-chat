"""Wire protocol: length-prefixed UTF-8 JSON frames and strict message validation.

Frame = 4-byte unsigned big-endian length N, then N bytes of UTF-8 JSON (1 <= N <= 8192).
Every message is a JSON object with ``v`` (always 1) and ``type``; the exact field set per
type is fixed, so unknown, missing or duplicate fields are refused.
"""

from __future__ import annotations

import asyncio
import json
import re
import struct
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

PROTOCOL_VERSION = 1
HEADER = struct.Struct(">I")
HEADER_SIZE = HEADER.size
MAX_FRAME = 8192
MIN_FRAME = 1

TEXT_MAX_CODEPOINTS = 1000
TEXT_MAX_BYTES = 4096
NICK_RE = re.compile(r"[A-Za-z0-9_]{3,24}")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_USERS_IN_RESULT = 1000

# Stable error codes (SRS section 3).
NICK_IN_USE = "NICK_IN_USE"
INVALID_FRAME = "INVALID_FRAME"
INVALID_MESSAGE = "INVALID_MESSAGE"
PROTOCOL_VERSION_ERR = "PROTOCOL_VERSION"
RATE_LIMIT = "RATE_LIMIT"
SERVER_BUSY = "SERVER_BUSY"
HELLO_TIMEOUT = "HELLO_TIMEOUT"
ERROR_CODES = frozenset(
    {NICK_IN_USE, INVALID_FRAME, INVALID_MESSAGE, PROTOCOL_VERSION_ERR, RATE_LIMIT, SERVER_BUSY, HELLO_TIMEOUT}
)

# Exact field sets per message type (and the direction each type may travel).
C2S_FIELDS: dict[str, frozenset[str]] = {
    "HELLO": frozenset({"v", "type", "nickname"}),
    "CHAT": frozenset({"v", "type", "client_msg_id", "text"}),
    "USERS": frozenset({"v", "type", "request_id"}),
    "PING": frozenset({"v", "type", "nonce"}),
    "PONG": frozenset({"v", "type", "nonce"}),
    "QUIT": frozenset({"v", "type"}),
}
S2C_FIELDS: dict[str, frozenset[str]] = {
    "WELCOME": frozenset({"v", "type", "session_id", "nickname", "server_time"}),
    "MESSAGE": frozenset({"v", "type", "server_seq", "sender", "text", "sent_at", "client_msg_id"}),
    "ACK": frozenset({"v", "type", "client_msg_id", "server_seq"}),
    "USERS_RESULT": frozenset({"v", "type", "request_id", "nicknames"}),
    "JOIN": frozenset({"v", "type", "nickname", "server_seq"}),
    "LEAVE": frozenset({"v", "type", "nickname", "server_seq"}),
    "PING": frozenset({"v", "type", "nonce"}),
    "PONG": frozenset({"v", "type", "nonce"}),
    "ERROR": frozenset({"v", "type", "code", "message", "fatal"}),
}

# Names nobody may take: they would let a user pose as the service or its operators.
RESERVED_NICKS = frozenset(
    {
        "server", "system", "admin", "administrator", "root", "sysop", "operator", "moderator", "mod",
        "host", "owner", "staff", "support", "service", "daemon", "bot", "console", "everyone", "all",
        "here", "channel", "nobody", "anonymous", "guest", "user", "test", "null", "undefined", "rawiya",
    }
)


class ProtocolError(Exception):
    """A protocol violation. ``code`` is one of ERROR_CODES; ``fatal`` closes the connection."""

    def __init__(self, code: str, message: str, fatal: bool) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fatal = fatal


class FrameError(ProtocolError):
    def __init__(self, message: str) -> None:
        super().__init__(INVALID_FRAME, message, fatal=True)


# ---------------------------------------------------------------------------
# Framing


def encode_frame(message: dict[str, Any]) -> bytes:
    """Serialise one message to a frame. Raises FrameError if it would exceed MAX_FRAME."""
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if not MIN_FRAME <= len(payload) <= MAX_FRAME:
        raise FrameError(f"frame payload of {len(payload)} bytes is outside 1..{MAX_FRAME}")
    return HEADER.pack(len(payload)) + payload


def check_length(length: int, max_frame: int = MAX_FRAME) -> None:
    if length < MIN_FRAME or length > max_frame:
        raise FrameError(f"frame length {length} is outside {MIN_FRAME}..{max_frame}")


class FrameDecoder:
    """Incremental decoder: feed any byte chunks, get back whole payloads.

    Handles a header split across reads, a payload split across reads and several frames
    coalesced in one read. The length is checked before any payload is buffered, so an
    oversized frame is refused without allocating it.
    """

    def __init__(self, max_frame: int = MAX_FRAME) -> None:
        self._buf = bytearray()
        self._need: int | None = None
        self._max = max_frame

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        out: list[bytes] = []
        while True:
            if self._need is None:
                if len(self._buf) < HEADER_SIZE:
                    break
                (length,) = HEADER.unpack_from(self._buf, 0)
                check_length(length, self._max)
                del self._buf[:HEADER_SIZE]
                self._need = length
            if len(self._buf) < self._need:
                break
            out.append(bytes(self._buf[: self._need]))
            del self._buf[: self._need]
            self._need = None
        return out

    @property
    def mid_frame(self) -> bool:
        """True when a frame has started but is not complete (EOF now is an error)."""
        return self._need is not None or len(self._buf) > 0


async def read_frame(reader: asyncio.StreamReader, frame_timeout: float, max_frame: int = MAX_FRAME) -> bytes | None:
    """Read one frame payload from a stream.

    Waits without limit for the first byte (idle time is the heartbeat's job); once a frame
    has started, the rest of it must arrive within ``frame_timeout`` seconds (slowloris guard).
    Returns None on a clean EOF between frames. EOF inside a frame raises FrameError.
    """
    first = await reader.read(1)
    if not first:
        return None
    try:
        rest = await asyncio.wait_for(reader.readexactly(HEADER_SIZE - 1), frame_timeout)
        (length,) = HEADER.unpack(first + rest)
        check_length(length, max_frame)
        return await asyncio.wait_for(reader.readexactly(length), frame_timeout)
    except asyncio.IncompleteReadError as exc:
        raise FrameError("connection closed in the middle of a frame") from exc
    except TimeoutError as exc:
        raise FrameError("frame not completed within the read timeout") from exc


# ---------------------------------------------------------------------------
# JSON and field validation


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ProtocolError(INVALID_FRAME, f"duplicate field {key!r}", fatal=True)
        obj[key] = value
    return obj


def _no_constants(name: str) -> Any:
    raise ProtocolError(INVALID_FRAME, f"non-standard JSON constant {name}", fatal=True)


def _check_unicode(value: Any) -> None:
    """Refuse lone surrogates (valid JSON escapes, but not valid Unicode text)."""
    if isinstance(value, str):
        try:
            value.encode("utf-8", "strict")
        except UnicodeEncodeError as exc:
            raise ProtocolError(INVALID_FRAME, "string is not valid Unicode", fatal=True) from exc
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_unicode(k)
            _check_unicode(v)
    elif isinstance(value, list):
        for item in value:
            _check_unicode(item)


def parse_payload(payload: bytes) -> dict[str, Any]:
    """Bytes -> JSON object with ``v`` == 1 and a string ``type``. Framing-level errors are fatal."""
    try:
        text = payload.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ProtocolError(INVALID_FRAME, "payload is not valid UTF-8", fatal=True) from exc
    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except ProtocolError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProtocolError(INVALID_FRAME, "payload is not valid JSON", fatal=True) from exc
    if not isinstance(obj, dict):
        raise ProtocolError(INVALID_FRAME, "payload must be a JSON object", fatal=True)
    _check_unicode(obj)
    if "v" not in obj or "type" not in obj:
        raise ProtocolError(INVALID_FRAME, "fields 'v' and 'type' are required", fatal=True)
    if type(obj["v"]) is not int or obj["v"] != PROTOCOL_VERSION:
        raise ProtocolError(PROTOCOL_VERSION_ERR, "unsupported protocol version", fatal=True)
    if not isinstance(obj["type"], str):
        raise ProtocolError(INVALID_FRAME, "'type' must be a string", fatal=True)
    return obj


def _fields(obj: dict[str, Any], table: dict[str, frozenset[str]]) -> str:
    mtype = obj["type"]
    expected = table.get(mtype)
    if expected is None:
        raise ProtocolError(INVALID_MESSAGE, f"unknown message type {mtype!r}", fatal=False)
    got = frozenset(obj)
    if got != expected:
        extra = sorted(got - expected)
        missing = sorted(expected - got)
        raise ProtocolError(INVALID_MESSAGE, f"{mtype}: unexpected fields {extra}, missing {missing}", fatal=False)
    return mtype


def is_valid_nickname(nick: Any) -> bool:
    return isinstance(nick, str) and NICK_RE.fullmatch(nick) is not None


def nick_key(nick: str) -> str:
    """Case-insensitive identity of a (validated, ASCII) nickname."""
    return nick.lower()


def is_reserved_nickname(nick: str) -> bool:
    return nick_key(nick) in RESERVED_NICKS


def has_forbidden_chars(text: str) -> bool:
    """Control characters (C0, DEL, C1, including newline and ESC) and bidi overrides are refused."""
    for ch in text:
        if unicodedata.category(ch) == "Cc" or ch in BIDI_CONTROLS:
            return True
    return False


BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")


def validate_text(text: Any) -> str:
    if not isinstance(text, str):
        raise ProtocolError(INVALID_MESSAGE, "text must be a string", fatal=False)
    n = len(text)
    if n < 1 or n > TEXT_MAX_CODEPOINTS:
        raise ProtocolError(INVALID_MESSAGE, f"text must be 1..{TEXT_MAX_CODEPOINTS} characters", fatal=False)
    if len(text.encode("utf-8")) > TEXT_MAX_BYTES:
        raise ProtocolError(INVALID_MESSAGE, f"text must be at most {TEXT_MAX_BYTES} bytes", fatal=False)
    if text.strip() == "":
        raise ProtocolError(INVALID_MESSAGE, "text must not be blank", fatal=False)
    if has_forbidden_chars(text):
        raise ProtocolError(INVALID_MESSAGE, "text contains control or bidi-override characters", fatal=False)
    return text


def validate_uuid(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ProtocolError(INVALID_MESSAGE, "client_msg_id must be a UUID string", fatal=False)
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise ProtocolError(INVALID_MESSAGE, "client_msg_id must be a UUID string", fatal=False) from exc
    return str(parsed)


def validate_client_message(obj: dict[str, Any]) -> dict[str, Any]:
    """Check the field set and values of a client->server message (after parse_payload)."""
    mtype = _fields(obj, C2S_FIELDS)
    if mtype == "HELLO":
        if not is_valid_nickname(obj["nickname"]):
            raise ProtocolError(INVALID_MESSAGE, "nickname must be 3-24 ASCII letters, digits or _", fatal=False)
    elif mtype == "CHAT":
        obj["client_msg_id"] = validate_uuid(obj["client_msg_id"])
        validate_text(obj["text"])
    elif mtype == "USERS":
        if not isinstance(obj["request_id"], str) or not REQUEST_ID_RE.fullmatch(obj["request_id"]):
            raise ProtocolError(INVALID_MESSAGE, "request_id must be 1-64 of [A-Za-z0-9_-]", fatal=False)
    elif mtype in ("PING", "PONG"):
        if not isinstance(obj["nonce"], str) or not NONCE_RE.fullmatch(obj["nonce"]):
            raise ProtocolError(INVALID_MESSAGE, "nonce must be 8-64 of [A-Za-z0-9_-]", fatal=False)
    return obj


def _int_field(obj: dict[str, Any], name: str, minimum: int = 1) -> None:
    v = obj[name]
    if type(v) is not int or v < minimum:
        raise ProtocolError(INVALID_MESSAGE, f"{name} must be an integer >= {minimum}", fatal=True)


def _timestamp_field(obj: dict[str, Any], name: str) -> None:
    v = obj[name]
    if not isinstance(v, str) or parse_utc(v) is None:
        raise ProtocolError(INVALID_MESSAGE, f"{name} must be an ISO 8601 UTC timestamp", fatal=True)


def validate_server_message(obj: dict[str, Any]) -> dict[str, Any]:
    """Client side: check a server->client message. A malformed server message is fatal."""
    try:
        mtype = _fields(obj, S2C_FIELDS)
    except ProtocolError as exc:
        raise ProtocolError(INVALID_MESSAGE, exc.message, fatal=True) from exc
    bad = ProtocolError(INVALID_MESSAGE, f"malformed {mtype} from server", fatal=True)
    if mtype == "WELCOME":
        if not is_valid_nickname(obj["nickname"]) or not isinstance(obj["session_id"], str):
            raise bad
        _timestamp_field(obj, "server_time")
    elif mtype == "MESSAGE":
        _int_field(obj, "server_seq")
        _timestamp_field(obj, "sent_at")
        if not isinstance(obj["sender"], str) or not isinstance(obj["text"], str):
            raise bad
        if obj["client_msg_id"] is not None and not isinstance(obj["client_msg_id"], str):
            raise bad
    elif mtype == "ACK":
        _int_field(obj, "server_seq")
        if not isinstance(obj["client_msg_id"], str):
            raise bad
    elif mtype == "USERS_RESULT":
        names = obj["nicknames"]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise bad
    elif mtype in ("JOIN", "LEAVE"):
        _int_field(obj, "server_seq")
        if not isinstance(obj["nickname"], str):
            raise bad
    elif mtype in ("PING", "PONG"):
        if not isinstance(obj["nonce"], str):
            raise bad
    elif mtype == "ERROR":
        if not isinstance(obj["code"], str) or not isinstance(obj["message"], str) or type(obj["fatal"]) is not bool:
            raise bad
    return obj


# ---------------------------------------------------------------------------
# Message constructors and time


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime | None:
    if not value.endswith("Z"):
        return None
    try:
        dt = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    return dt


def msg(mtype: str, **fields: Any) -> dict[str, Any]:
    return {"v": PROTOCOL_VERSION, "type": mtype, **fields}


def error_msg(code: str, message: str, fatal: bool) -> dict[str, Any]:
    return msg("ERROR", code=code, message=message, fatal=fatal)


@dataclass(frozen=True)
class Limits:
    """Protocol and resource limits. Defaults are the SRS values."""

    max_connections: int = 50
    chat_rate_per_s: float = 5.0
    chat_burst: int = 10
    output_queue: int = 64
    write_timeout: float = 5.0
    frame_read_timeout: float = 10.0
    hello_timeout: float = 5.0
    idle_before_ping: float = 30.0
    pong_timeout: float = 10.0
    close_timeout: float = 5.0
    dedup_window: int = 256
    max_frame: int = MAX_FRAME
    abuse_threshold: int = 20
    abuse_window: float = 10.0
