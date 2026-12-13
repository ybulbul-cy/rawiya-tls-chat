from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from rawiya import protocol as p


def frame_of(payload: bytes) -> bytes:
    return p.HEADER.pack(len(payload)) + payload


def chat(text: str = "hi", **extra) -> dict:
    return p.msg("CHAT", client_msg_id=str(uuid.uuid4()), text=text, **extra)


# --- framing (FR-04, TC-02, TC-03) ------------------------------------------------


def test_encode_decode_roundtrip_arabic():
    m = chat("مرحبا يا جماعة")
    frames = p.FrameDecoder().feed(p.encode_frame(m))
    assert [json.loads(f) for f in frames] == [m]


def test_header_split_byte_by_byte():
    m = chat("split")
    data = p.encode_frame(m)
    dec = p.FrameDecoder()
    out = []
    for i in range(len(data)):
        out += dec.feed(data[i : i + 1])
        if i < len(data) - 1:
            assert dec.mid_frame
    assert [json.loads(f) for f in out] == [m]
    assert not dec.mid_frame


def test_header_and_payload_in_separate_chunks():
    data = p.encode_frame(chat("x"))
    dec = p.FrameDecoder()
    assert dec.feed(data[:2]) == []
    assert dec.feed(data[2:4]) == []
    assert dec.feed(data[4:10]) == []
    assert len(dec.feed(data[10:])) == 1


def test_coalesced_frames_in_one_chunk():
    msgs = [chat(f"m{i}") for i in range(5)]
    blob = b"".join(p.encode_frame(m) for m in msgs)
    out = p.FrameDecoder().feed(blob + p.encode_frame(msgs[0])[:3])
    assert [json.loads(f) for f in out] == msgs


@pytest.mark.parametrize("length", [0, 8193, 2**32 - 1])
def test_bad_length_rejected_from_header_alone(length):
    dec = p.FrameDecoder()
    with pytest.raises(p.FrameError) as ei:
        dec.feed(p.HEADER.pack(length))  # no payload bytes are needed to refuse it
    assert ei.value.code == p.INVALID_FRAME and ei.value.fatal


def test_max_length_payload_accepted():
    payload = b'{"v":1,"type":"QUIT"' + b" " * (8192 - 21) + b"}"
    assert len(payload) == 8192
    assert p.FrameDecoder().feed(frame_of(payload)) == [payload]


def test_encode_refuses_oversized_message():
    with pytest.raises(p.FrameError):
        p.encode_frame(p.msg("CHAT", client_msg_id="x", text="a" * 9000))


def _reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


def test_read_frame_clean_eof_returns_none():
    async def go():
        return await p.read_frame(_reader(b""), 1.0)

    assert asyncio.run(go()) is None


def test_read_frame_eof_inside_frame_is_error():
    async def go():
        await p.read_frame(_reader(p.encode_frame(chat())[:7]), 1.0)

    with pytest.raises(p.FrameError):
        asyncio.run(go())


def test_read_frame_eof_inside_header_is_error():
    async def go():
        await p.read_frame(_reader(b"\x00\x00"), 1.0)

    with pytest.raises(p.FrameError):
        asyncio.run(go())


def test_read_frame_stalled_frame_times_out():
    async def go():
        await p.read_frame(_reader(p.encode_frame(chat())[:6], eof=False), 0.2)

    with pytest.raises(p.FrameError, match="read timeout"):
        asyncio.run(go())


def test_read_frame_two_frames_in_order():
    a, b = chat("a"), chat("b")

    async def go():
        r = _reader(p.encode_frame(a) + p.encode_frame(b))
        return [json.loads(await p.read_frame(r, 1.0)), json.loads(await p.read_frame(r, 1.0)), await p.read_frame(r, 1.0)]

    assert asyncio.run(go()) == [a, b, None]


def test_read_frame_rejects_oversized_length():
    async def go():
        await p.read_frame(_reader(p.HEADER.pack(9000) + b"x" * 10), 1.0)

    with pytest.raises(p.FrameError):
        asyncio.run(go())


# --- JSON level (FR-10, TC-03) -------------------------------------------------------


@pytest.mark.parametrize(
    "payload,code",
    [
        (b"\xff\xfe{}", p.INVALID_FRAME),  # invalid UTF-8
        (b"\xc3\x28", p.INVALID_FRAME),
        (b"[1,2,3]", p.INVALID_FRAME),  # JSON list
        (b'"text"', p.INVALID_FRAME),
        (b"{not json", p.INVALID_FRAME),
        (b'{"v":1,"type":"QUIT","v":1}', p.INVALID_FRAME),  # duplicate field
        (b'{"v":NaN,"type":"QUIT"}', p.INVALID_FRAME),
        (b'{"v":1,"type":"PING","nonce":Infinity}', p.INVALID_FRAME),
        (b'{"v":1,"type":"CHAT","text":"\\ud800","client_msg_id":"x"}', p.INVALID_FRAME),  # lone surrogate
        (b'{"type":"QUIT"}', p.INVALID_FRAME),
        (b'{"v":1}', p.INVALID_FRAME),
        (b'{"v":1,"type":5}', p.INVALID_FRAME),
        (b'{"v":2,"type":"QUIT"}', p.PROTOCOL_VERSION_ERR),
        (b'{"v":true,"type":"QUIT"}', p.PROTOCOL_VERSION_ERR),
        (b'{"v":1.0,"type":"QUIT"}', p.PROTOCOL_VERSION_ERR),
        (b'{"v":"1","type":"QUIT"}', p.PROTOCOL_VERSION_ERR),
    ],
)
def test_parse_payload_fatal_errors(payload, code):
    with pytest.raises(p.ProtocolError) as ei:
        p.parse_payload(payload)
    assert ei.value.code == code
    assert ei.value.fatal


def test_parse_payload_deep_nesting_is_rejected_not_crash():
    payload = b'{"v":1,"type":"X","a":' + b"[" * 100000 + b"]" * 100000 + b"}"
    with pytest.raises(p.ProtocolError):
        p.parse_payload(payload)


def test_parse_payload_ok():
    assert p.parse_payload(b'{"v":1,"type":"QUIT"}') == {"v": 1, "type": "QUIT"}


# --- message validation -------------------------------------------------------------


def _soft(obj):
    with pytest.raises(p.ProtocolError) as ei:
        p.validate_client_message(obj)
    assert not ei.value.fatal
    return ei.value


def test_unknown_type_is_invalid_message():
    assert _soft(p.msg("TELEPORT")).code == p.INVALID_MESSAGE


def test_server_types_from_client_are_refused():
    e = _soft(p.msg("MESSAGE", server_seq=1, sender="x", text="y", sent_at=p.utc_now(), client_msg_id=None))
    assert e.code == p.INVALID_MESSAGE


def test_sender_field_on_chat_is_refused():
    e = _soft(chat("hello", sender="someone_else"))
    assert "sender" in e.message


def test_missing_field_refused():
    _soft(p.msg("CHAT", text="no id"))


@pytest.mark.parametrize("nick", ["ab", "a" * 25, "nadia-k7", "نادية", "na dia", "", 7, None, "nadia\u0000"])
def test_bad_nicknames(nick):
    assert _soft(p.msg("HELLO", nickname=nick)).code == p.INVALID_MESSAGE


@pytest.mark.parametrize("nick", ["abc", "a" * 24, "Nadia_K7", "___", "x9_Y"])
def test_good_nicknames(nick):
    assert p.validate_client_message(p.msg("HELLO", nickname=nick))["nickname"] == nick


def test_reserved_nickname_is_case_insensitive():
    assert p.is_reserved_nickname("ADMIN") and p.is_reserved_nickname("Server")
    assert not p.is_reserved_nickname("nadia_k7")


def test_text_limits():
    p.validate_client_message(chat("a"))
    p.validate_client_message(chat("ب" * 1000))
    p.validate_client_message(chat("\U0001f600" * 1000))  # 4000 bytes: within 4096
    for bad in ["", "a" * 1001, "   ", 5, None]:
        _soft(chat(bad))


@pytest.mark.parametrize("bad", ["line1\nline2", "\x1b[31mred", "bell\x07", "tab\there", "x\x7f", "c1\x9b31m",
                                 "rtl‮evil", "iso⁦x"])
def test_text_with_controls_or_bidi_overrides_refused(bad):
    _soft(chat(bad))


def test_arabic_with_normal_marks_accepted():
    p.validate_client_message(chat("السَّلامُ عليكم ‏!"))  # RLM is a normal mark, not an override


@pytest.mark.parametrize("mid", ["not-a-uuid", "", 12, "0" * 36, "{12345678-1234-1234-1234-123456789012}"])
def test_bad_message_ids(mid):
    _soft(p.msg("CHAT", client_msg_id=mid, text="x"))


def test_uuid_is_normalised():
    u = str(uuid.uuid4()).upper()
    assert p.validate_client_message(p.msg("CHAT", client_msg_id=u, text="x"))["client_msg_id"] == u.lower()


@pytest.mark.parametrize("obj", [p.msg("USERS", request_id=""), p.msg("USERS", request_id="a b"),
                                 p.msg("PING", nonce="short"), p.msg("PONG", nonce=7)])
def test_bad_request_ids_and_nonces(obj):
    _soft(obj)


def test_good_misc_messages():
    for obj in [p.msg("USERS", request_id="r1"), p.msg("PING", nonce="abcdefgh"), p.msg("QUIT")]:
        p.validate_client_message(obj)


def test_server_message_validation():
    good = [
        p.msg("WELCOME", session_id="s", nickname="nadia_k7", server_time=p.utc_now()),
        p.msg("MESSAGE", server_seq=1, sender="a", text="b", sent_at=p.utc_now(), client_msg_id="x"),
        p.msg("ACK", client_msg_id="x", server_seq=3),
        p.msg("USERS_RESULT", request_id="r", nicknames=["abc"]),
        p.msg("JOIN", nickname="abc", server_seq=2),
        p.msg("PONG", nonce="abcdefgh"),
        p.error_msg(p.RATE_LIMIT, "slow", False),
    ]
    for g in good:
        p.validate_server_message(g)
    bad = [
        p.msg("MESSAGE", server_seq=0, sender="a", text="b", sent_at=p.utc_now(), client_msg_id="x"),
        p.msg("MESSAGE", server_seq=1, sender="a", text="b", sent_at="yesterday", client_msg_id="x"),
        p.msg("ACK", client_msg_id="x", server_seq=True),
        p.msg("USERS_RESULT", request_id="r", nicknames="abc"),
        p.msg("ERROR", code="X", message="m", fatal="yes"),
        p.msg("WELCOME", session_id="s", nickname="no way", server_time=p.utc_now()),
        p.msg("HELLO", nickname="abc"),
        p.msg("MESSAGE", server_seq=1, sender="a", text="b", sent_at=p.utc_now(), client_msg_id="x", extra=1),
    ]
    for b in bad:
        with pytest.raises(p.ProtocolError) as ei:
            p.validate_server_message(b)
        assert ei.value.fatal


def test_utc_timestamps_are_iso_8601_utc():
    ts = p.utc_now()
    assert ts.endswith("Z") and p.parse_utc(ts).utcoffset().total_seconds() == 0
    assert p.parse_utc("2026-12-12T10:00:00+02:00") is None
    assert p.parse_utc("garbageZ") is None


def test_error_codes_are_the_stable_set():
    assert p.ERROR_CODES == {"NICK_IN_USE", "INVALID_FRAME", "INVALID_MESSAGE", "PROTOCOL_VERSION", "RATE_LIMIT",
                             "SERVER_BUSY", "HELLO_TIMEOUT"}
