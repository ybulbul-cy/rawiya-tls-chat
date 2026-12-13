"""Structured operational log: one JSON object per line on stderr.

Only events and metadata are logged (connect, disconnect, rate limit, errors). Message text,
nicknames' messages and key material are never passed to this module; ``event`` refuses
fields whose names suggest content or secrets as a second line of defence.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
FORBIDDEN_FIELDS = frozenset({"text", "message_text", "payload", "body", "key", "private_key", "password", "secret"})


class EventLog:
    def __init__(self, stream: TextIO | None = None, level: str = "info") -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._min = LEVELS[level]

    def event(self, name: str, level: str = "info", **fields: Any) -> None:
        if LEVELS[level] < self._min:
            return
        bad = FORBIDDEN_FIELDS.intersection(fields)
        if bad:
            raise ValueError(f"refusing to log content fields: {sorted(bad)}")
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": level,
            "event": name,
            **fields,
        }
        try:
            self._stream.write(json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n")
            self._stream.flush()
        except (OSError, ValueError):
            pass  # logging must never take the server down


class NullLog(EventLog):
    def __init__(self) -> None:  # noqa: D401 - silent log for tests
        super().__init__(stream=None, level="error")
        self._min = 100
