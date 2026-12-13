# rawiya architecture

## Layout

```
src/rawiya/
  protocol.py   framing, strict JSON parsing, field validation, error codes, Limits
  config.py     validated server and client settings (port, host, TLS files, key permissions, limits)
  logging.py    JSON-lines event log; refuses fields that could carry message text or secrets
  room.py       membership registry and dispatcher: nicknames, server_seq, fan-out, JOIN/LEAVE
  session.py    one connection: state machine, reader/writer tasks, rate limit, dedup, heartbeat
  server.py     TLS listener, connection cap, signal handling, graceful shutdown, CLI
  client.py     terminal client: TLS connect, safe display, commands, heartbeat, CLI
scripts/
  make_lab_certs.py   private lab CA + server certificate (openssl CLI)
  load_test.py        50-client load run (NFR-01/02/03, TC-13)
  record_journey.py   records docs/journey-output.txt with the real CLIs
tests/unit/           protocol, config, room/session parts, client display, static security scan
tests/integration/    real sockets and TLS, in-process and as subprocesses
```

## Server

- `asyncio.start_server` with the TLS context (TLS 1.2+, no compression, 10 s handshake timeout).
- Each accepted connection gets a `Session` with two tasks:
  - **reader**: `read_frame` → parse → validate → handle. It yields to the loop after each message,
    so a client that sent a burst cannot starve the writers of the other sessions.
  - **writer**: takes frames from the session's own queue (at most 64) and writes them with
    `drain()` under a 5 s timeout.
- **Room** is owned by the event loop (single thread), so no lock is needed and nothing is awaited
  while the membership is changed. `publish_chat` gives the message the next `server_seq` and puts it
  on every member's queue synchronously with `put_nowait`. A member whose queue is full is closed as a
  slow reader; the others are not delayed.
- The sender identity comes from the session (`member.nickname`), never from the client.
- Rate limit: a token bucket per session (5 tokens/s, capacity 10), checked before dedup.
- Timeouts: HELLO 5 s (absolute), frame 10 s after its first byte, write 5 s, idle 30 s → PING,
  PONG 10 s, close/flush 5 s.
- Connection cap: when 50 sessions exist (or shutdown has begun) a new connection gets
  `ERROR SERVER_BUSY` (fatal) and is closed.
- Clean-up runs in `finally`: cancel the reader and heartbeat, release the nickname (LEAVE is sent
  once), let the writer flush if the close is graceful, then `writer.close()` and `wait_closed()`,
  with `abort()` as the last resort.
- Shutdown (SIGINT/SIGTERM, handlers installed before the "listening" line): stop accepting, ask every
  session to close, wait, close the listener, exit 0. Tests check that no tasks and no sockets remain.

## Client

- One asyncio loop with a receive task, a heartbeat task and an input task. Standard input is read in a
  dedicated daemon thread that hands lines to the loop, so typing never blocks the network.
- Every string from the network passes `safe_display`: C0/C1 controls, line/paragraph separators,
  surrogates and bidi overrides are replaced by visible `\xNN` / `\uNNNN`; long values are cut.
- Lines from the user are checked locally before sending (`/users`, `/help`, `/quit`, `//` escape,
  unknown commands and invalid text never leave the machine).
- TLS: `ssl.create_default_context(cafile=lab CA)` — only the lab CA is trusted, hostname checking on,
  TLS 1.2 minimum.

## Event log

One JSON object per line on stderr: `ts`, `level`, `event` and plain fields such as `session` (a random
8-character id), `nickname`, `peer`, `reason`, `code`. Events: listening, connect, join, leave,
disconnect, protocol_error, client_error, rate_limited, slow_reader, write_timeout, abuse_disconnect,
heartbeat_timeout, server_busy, session_crash, shutdown_begin, shutdown_done. The logger refuses fields named `text`,
`payload`, `key`, `password` and similar, so message text and secrets cannot be logged by mistake.

## Threat model (SRS §5) and where each is handled

| Threat | Handling |
|---|---|
| Malformed frame | length checked from the header, strict JSON parser, fatal INVALID_FRAME |
| Slowloris | 10 s per frame after its first byte, 5 s for HELLO, TLS handshake 10 s |
| Flood | token bucket 5/s burst 10, abuse cut-off, 50-connection cap |
| Slow reader | 64-frame queue, 5 s write timeout, disconnect only that session |
| Spoofed sender | `sender` field refused from clients; identity is server-assigned |
| TLS MITM | lab CA only, hostname verification, TLS 1.2+ |
| Escape injection | refused on input by the server, escaped on display by the client |
| Resource leaks | clean-up in `finally`, verified by task and fd counts after 100 reconnects |
| Exposure | loopback by default, no wildcard or public bind, no default port |
