# rawiya 1.0.0 — LAB NOTEBOOK TCP Chat

A terminal chat for one public room, client and server, over TCP with TLS. It is a networking lab:
length-prefixed framing, asyncio concurrency, TLS with a private lab CA, heartbeats, rate limits,
slow-reader protection and clean shutdown. Python standard library only at runtime.

It is not end-to-end encrypted (TLS protects the wire; the server reads messages), nicknames are not
real identities, and nothing is stored: no accounts, no history, no files.

Requirements: Linux, Python 3.11 or newer (tested on 3.13.18), the `openssl` command for the lab
certificates. Windows is not claimed for this release.

## 1. Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install .                      # no runtime dependencies
pip install -r requirements-dev.txt   # only to run the tests
```

This gives two commands, `rawiya-server` and `rawiya-client` (the same as `python -m rawiya.server`
and `python -m rawiya.client`).

## 2. Make the lab certificates

```bash
python scripts/make_lab_certs.py --out ~/.rawiya-lab
```

This creates a private CA and a server certificate for `localhost`, `127.0.0.1` and `::1`, with keys
readable only by you (mode 600). Clients get `lab-ca.crt`; nobody gets the keys. Details and options
(extra SAN names, lifetime) are in `docs/CERTS.md`. Keys and certificates are never committed
(`.gitignore`).

## 3. Run the server

There is no default port. Pick one (1024–65535) or let the server pick a random free one:

```bash
rawiya-server --port auto --cert ~/.rawiya-lab/server.crt --key ~/.rawiya-lab/server.key
# rawiya server listening on 127.0.0.1:41873 (TLS)
```

It listens on 127.0.0.1 by default. Ctrl+C (SIGINT) or SIGTERM stops accepting, closes every session
and exits 0. The event log (JSON lines, no message text) goes to stderr; `--log-level` sets it.

Other options: `--host` (loopback; a private LAN address only with `--allow-lan`; wildcard and public
addresses are refused), `--max-connections` (default and maximum 50), `--insecure-local` (plaintext on
loopback only, for the Wireshark lesson; prints a warning).

## 4. Join with three clients (in three terminals)

```bash
rawiya-client --port 41873 --ca ~/.rawiya-lab/lab-ca.crt --name nadia_k7
rawiya-client --port 41873 --ca ~/.rawiya-lab/lab-ca.crt --name tariq_q2
rawiya-client --port 41873 --ca ~/.rawiya-lab/lab-ca.crt --name selma_x9
```

`--host` defaults to `localhost` and must match a name in the server certificate. Nicknames are 3–24
ASCII letters, digits or `_`, unique regardless of case; names such as `admin`, `server` or `root` are
reserved.

Type a line to send it; everyone (you included) sees `HH:MM sender: text` in their local time.

| Input | Effect |
|---|---|
| `/users` | list who is online |
| `/help` | list commands |
| `/quit` or Ctrl+D | leave (others see `* name left`) |
| `//text` | send a line that starts with `/` |
| any other `/word` | local error, nothing is sent |

Text from other people is shown with every control, escape and bidi-override character turned into a
visible `\x1b`-style escape, so nobody can colour, move or clear your terminal.

Client exit codes: 0 normal, 2 usage, 3 cannot connect (TLS or network), 4 refused by the server
(nickname in use, server full), 5 connection lost.

A recorded run of exactly this journey is in `docs/journey-output.txt`
(`python scripts/record_journey.py` recreates it).

## 5. Tests and checks

```bash
pytest                                # 201 tests, about 25 s
pytest --cov=rawiya --cov-report=term-missing
python scripts/load_test.py           # 50 TLS clients, 20 msg/s for 60 s, writes docs/perf/load-results.json
```

Results of the release run: `docs/TEST_REPORT.md`, `docs/ACCEPTANCE_MATRIX.md`.

## Documents

- `docs/SRS.md` — the specification, with the build's implementation notes at the end
- `docs/PROTOCOL.md` — wire format, messages, errors, example frames
- `docs/ARCHITECTURE.md` — modules, tasks, limits, shutdown
- `docs/CERTS.md` — lab CA and certificates, and the optional Wireshark lesson
- `docs/TEST_REPORT.md` — what was run and the results, including TLS and load
- `docs/ACCEPTANCE_MATRIX.md` — every FR and NFR with its tests and status
- `CHANGELOG.md`
