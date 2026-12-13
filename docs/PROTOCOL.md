# rawiya wire protocol, version 1

## Transport

- TCP, wrapped in TLS 1.2 or newer (plaintext only with `--insecure-local` on loopback).
- A TCP stream has no message boundaries, so every message is a **frame**:

```
+--------------------+---------------------------------+
| length N (4 bytes) | N bytes: UTF-8 JSON object      |
| unsigned, big end. |                                 |
+--------------------+---------------------------------+
```

- `1 <= N <= 8192`. The length is checked from the 4-byte header alone, before any payload is read,
  so an oversized claim never causes a large allocation. `N = 0` or `N > 8192` is fatal.
- The reader handles split reads (a header delivered byte by byte, a payload in pieces) and coalesced
  reads (several frames in one TCP segment). EOF in the middle of a frame is a connection error.
- Once the first byte of a frame arrives, the whole frame must arrive within 10 s (slowloris defence).
- Payloads are written compactly: `json.dumps(obj, ensure_ascii=False, separators=(",", ":"))`.

## Payload rules

- A JSON object, nothing else. `v` (the integer 1) and `type` (a string) are required.
- Unknown fields, missing fields, duplicate keys, `NaN`/`Infinity`, invalid UTF-8 and lone surrogates
  are refused.
- Timestamps are ISO 8601 UTC with milliseconds and a `Z` suffix, for example `2026-12-12T12:24:24.665Z`.
- `nickname`: 3–24 of `[A-Za-z0-9_]`, unique ignoring case; 29 reserved names are refused
  (`admin`, `server`, `system`, `root`, `moderator`, `everyone`, …, see `protocol.RESERVED_NICKS`).
- `text`: 1–1000 Unicode code points and at most 4096 UTF-8 bytes, not blank, with no C0/C1 control
  characters (newline and tab included) and no bidi overrides (U+202A–U+202E, U+2066–U+2069).
- `client_msg_id`: a UUID string (normalised to lower case). `request_id`: 1–64 of `[A-Za-z0-9_-]`.
  `nonce`: 8–64 of `[A-Za-z0-9_-]`.

## Messages

| Direction | type | Fields (exactly these) |
|---|---|---|
| C→S | HELLO | v, type, nickname |
| S→C | WELCOME | v, type, session_id, nickname, server_time |
| C→S | CHAT | v, type, client_msg_id, text |
| S→C | MESSAGE | v, type, server_seq, sender, text, sent_at, client_msg_id |
| S→C | ACK | v, type, client_msg_id, server_seq |
| C→S | USERS | v, type, request_id |
| S→C | USERS_RESULT | v, type, request_id, nicknames |
| S→C | JOIN / LEAVE | v, type, nickname, server_seq |
| S↔C | PING / PONG | v, type, nonce |
| C→S | QUIT | v, type |
| S→C | ERROR | v, type, code, message, fatal |

A client that sends a server-only type, or a `sender` field on CHAT, gets `INVALID_MESSAGE`. The
`sender` of every MESSAGE is the nickname bound to the sending session on the server.

## Session states

```
CONNECTED --TLS ok--> HELLO_PENDING --valid HELLO--> ACTIVE --QUIT / error / EOF / shutdown--> CLOSING --> CLOSED
```

- HELLO must arrive within 5 s of the connection, otherwise `HELLO_TIMEOUT` (fatal).
- Before HELLO only PING and QUIT are answered; anything else gets `INVALID_MESSAGE` (not fatal).
- A refused HELLO (`NICK_IN_USE`, reserved or invalid name) can be retried on the same connection.
- A second HELLO after WELCOME gets `INVALID_MESSAGE`.
- On WELCOME the server sends JOIN to everyone, the newcomer included. No earlier messages are sent:
  there is no history.
- CLOSING flushes queued frames for up to 5 s, then closes the socket.

## Ordering, ACK and duplicates

- One room per server. `server_seq` starts at 1 for each server run and is shared by MESSAGE, JOIN and
  LEAVE, so every client sees the same order.
- On CHAT the server sends MESSAGE to every member (the sender too), then ACK to the sender. ACK means
  "accepted by the server", not "read by the others".
- Each session remembers its last 256 `client_msg_id`s. The same id with the same text gets the ACK
  again and is not broadcast twice; the same id with different text gets `INVALID_MESSAGE`.
- The client never resends unconfirmed messages after a reconnect; it reports how many were not
  confirmed.

## Heartbeat

The server sends PING with a random nonce after 30 s without traffic from a client; the client must
answer PONG with the same nonce within 10 s, or it is disconnected. The client does the same towards
the server and exits with code 5 if the server goes silent.

## Errors

| code | When | fatal |
|---|---|---|
| INVALID_FRAME | bad length, not UTF-8, not JSON, not an object, duplicate key, NaN, missing v/type | yes |
| PROTOCOL_VERSION | `v` is not the integer 1 | yes |
| INVALID_MESSAGE | unknown type, wrong fields, bad text, id reused with other text, not allowed in this state | no |
| NICK_IN_USE | nickname taken (any case) | no |
| RATE_LIMIT | more than 5 CHAT/s (burst 10) | no |
| SERVER_BUSY | 50 connections already, or the server is shutting down | yes |
| HELLO_TIMEOUT | no HELLO within 5 s | yes |

Non-fatal errors become fatal when a session collects 20 of them within 10 s (abuse cut-off); the last
ERROR then carries `fatal: true` and the connection closes.

A slow reader (its 64-frame output queue is full, or a write stalls for 5 s) is disconnected without an
ERROR frame, because it is not reading; the others are not delayed.

## Example frames (synthetic)

The first 4 bytes are the length in hex, then the JSON as sent.

```
HELLO   0000002c  {"v":1,"type":"HELLO","nickname":"nadia_k7"}
CHAT    00000060  {"v":1,"type":"CHAT","client_msg_id":"3f2b8c1e-7a4d-4b9e-9c21-5d6e7f8a9b0c","text":"مرحبا"}
ERROR   0000005d  {"v":1,"type":"ERROR","code":"NICK_IN_USE","message":"nickname already in use","fatal":false}
```

`مرحبا` is 5 code points and 10 UTF-8 bytes, which is why the CHAT frame is 96 bytes long.

Frames the server refuses and then disconnects (all from `tests/integration/test_chat_flow.py`):
length `00000000`; length `00002001` (8193); `[1,2,3]` (a list); bytes `ff fe fd fc` (not UTF-8); a
truncated object (not JSON); `{"v":2,"type":"HELLO","nickname":"nadia_k7"}` (`PROTOCOL_VERSION`).
Duplicate keys and `NaN` are refused the same way (`tests/unit/test_protocol.py`).
