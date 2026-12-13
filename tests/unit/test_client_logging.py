from __future__ import annotations

import io
import json
import os
import time

import pytest

from rawiya import protocol as p
from rawiya.client import clock_hhmm, format_event, parse_input_line, safe_display
from rawiya.logging import EventLog, NullLog


@pytest.mark.parametrize(
    "raw,shown",
    [
        ("\x1b[31mred\x1b[0m", "\\x1b[31mred\\x1b[0m"),
        ("\x1b]0;owned\x07", "\\x1b]0;owned\\x07"),  # OSC window-title change
        ("a\nb\rc", "a\\x0ab\\x0dc"),
        ("bs\x08\x08", "bs\\x08\\x08"),
        ("c1\x9b2J", "c1\\x9b2J"),
        ("x‮evil", "x\\u202eevil"),
        ("ls x", "ls\\u2028x"),
        ("مرحبا بالعالم", "مرحبا بالعالم"),
        ("plain text", "plain text"),
    ],
)
def test_safe_display(raw, shown):
    assert safe_display(raw) == shown
    assert "\x1b" not in safe_display(raw) and "\n" not in safe_display(raw)


def test_safe_display_limit():
    assert len(safe_display("a" * 10000)) == 4000


def test_parse_input_line():
    assert parse_input_line("hello\n") == ("send", "hello")
    assert parse_input_line("   \n") == ("skip", None)
    assert parse_input_line("/users\n") == ("users", None)
    assert parse_input_line("/HELP") == ("help", None)
    assert parse_input_line("/quit") == ("quit", None)
    kind, why = parse_input_line("/kick someone")
    assert kind == "error" and "unknown command /kick" in why
    assert parse_input_line("//shrug") == ("send", "/shrug")
    assert parse_input_line("a" * 1001)[0] == "error"
    assert parse_input_line("tab\there")[0] == "error"
    assert parse_input_line("مرحبا\r\n") == ("send", "مرحبا")


def test_format_event_lines(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        m = p.msg("MESSAGE", server_seq=1, sender="nadia_k7", text="hi \x1b[2J", sent_at="2026-12-12T09:05:00.000Z",
                  client_msg_id="x")
        assert format_event(m) == "09:05 nadia_k7: hi \\x1b[2J"
        assert format_event(p.msg("JOIN", nickname="tariq_q2", server_seq=2)).endswith("* tariq_q2 joined")
        assert format_event(p.msg("LEAVE", nickname="tariq_q2", server_seq=3)).endswith("* tariq_q2 left")
        assert format_event(p.msg("USERS_RESULT", request_id="r", nicknames=["a1_", "b2_"])) == "* online (2): a1_, b2_"
        assert format_event(p.error_msg("RATE_LIMIT", "slow", False)) == "! RATE_LIMIT: slow"
        assert format_event(p.error_msg("SERVER_BUSY", "full", True)) == "! SERVER_BUSY: full (disconnected)"
        assert format_event(p.msg("ACK", client_msg_id="x", server_seq=1)) is None
        assert clock_hhmm("2026-12-12T23:59:59.000Z") == "23:59"
        assert len(clock_hhmm()) == 5 and len(clock_hhmm("bad")) == 5
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_clock_uses_local_zone(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Jerusalem")
    time.tzset()
    try:
        assert clock_hhmm("2026-12-12T10:00:00.000Z") == "12:00"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_event_log_is_json_and_refuses_content_fields():
    buf = io.StringIO()
    log = EventLog(buf, level="info")
    log.event("connect", session="abc", peer="127.0.0.1:1")
    log.event("noise", "debug", session="abc")  # below level: dropped
    lines = [json.loads(x) for x in buf.getvalue().splitlines()]
    assert len(lines) == 1 and lines[0]["event"] == "connect" and lines[0]["ts"].endswith("Z")
    for field in ("text", "key", "payload", "password"):
        with pytest.raises(ValueError):
            log.event("oops", **{field: "secret"})


def test_event_log_survives_closed_stream():
    buf = io.StringIO()
    log = EventLog(buf)
    buf.close()
    log.event("connect", session="x")  # must not raise
    NullLog().event("anything", "error", session="y")
