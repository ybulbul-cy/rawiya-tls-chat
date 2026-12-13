# Changelog

## 1.0.0 — 2026-12-12

First release of the LAB NOTEBOOK TCP Chat lab, built to `docs/SRS.md` (TCP_CHAT_SRS v1.0.0).

- Length-prefixed JSON protocol v1 over TCP (4-byte big-endian length, 1..8192 bytes), strict parsing:
  duplicate or unknown fields, NaN, bad UTF-8, lone surrogates and wrong `v` are refused.
- asyncio server: one session task per connection, a separate writer queue (64 frames), one room
  dispatcher with a single `server_seq`, server-assigned sender identity, ACK and 256-entry dedup,
  token-bucket rate limit (5/s, burst 10), HELLO/frame/write/heartbeat/close timeouts, 50-connection
  cap with `SERVER_BUSY`, graceful SIGINT/SIGTERM shutdown, JSON event log without message text.
- TLS 1.2+ with a private lab CA, hostname checks on the client, no system trust store; plaintext only
  with `--insecure-local` on loopback, with warnings.
- Terminal client: `HH:MM sender: text`, `/users`, `/help`, `/quit`, `//` escape, local errors for
  unknown commands, every control/bidi/escape character from the network shown as a visible escape.
- Hardening by owner's rule: package named `rawiya` (not `tcpchat`), no default port (`--port` is
  required, `auto` picks a random one), reserved nicknames (admin, server, root, …) refused, random
  suffixes in lab certificate names, private keys must be mode 600.
- Fixed during testing: a burst of buffered frames could starve writer tasks (fairness yield added);
  a SIGINT right after the ready line could kill the server before its handlers were installed.
