# Test report — rawiya 1.0.0

Run date: 2026-12-12. Host: Linux 6.18 x86-64, 4 vCPU, 16 GB RAM, Python 3.13.18, OpenSSL 3.0.13.
Test tools: pytest 9.1.1, pytest-cov 7.1.0, coverage 7.18.0 (`requirements-dev.txt`).
All results below come from real runs; the raw output is in `docs/test-output/` and `docs/perf/`.
The release check from the source archive in a clean directory is in `RELEASE_CHECK.txt` next to the
archive.

## 1. Automated suite

| File | Tests | What it covers |
|---|---:|---|
| unit/test_protocol.py | 76 | framing (split, coalesced, 0/8193, EOF, stall), strict JSON, every field rule, server-message checks, error codes |
| unit/test_config.py | 36 | ports, hosts (wildcard, public, LAN), TLS files, key permissions, insecure mode, limits |
| unit/test_room_session.py | 8 | case-insensitive names, sequence/fan-out, LEAVE once, full member, token bucket, dedup window |
| unit/test_client_logging.py | 15 | safe display of controls/ANSI/bidi, input parsing, output format, local clock, event log |
| unit/test_static_security.py | 3 | AST scan: no eval/exec/compile/pickle/marshal/subprocess/shell; loopback default, no fixed port; reserved names |
| integration/test_chat_flow.py | 30 | real TLS sockets against the in-process server: TC-01, TC-03..06, TC-08, TC-10, TC-12, FR-05/08/09/11/16, NFR-03 |
| integration/test_tls.py | 9 | trusted CA, untrusted CA, hostname and IP mismatch, no system store, TLS 1.1 refused, TLS/plaintext mix-ups |
| integration/test_client_inprocess.py | 6 | the client class against a real server: commands, ACK, EOF, PING, dead server, refusals, unconfirmed messages |
| integration/test_cli_process.py | 20 | real processes: start/stop, bad config, port in use, 3-client CLI journey, kill -9 client, SIGINT/SIGTERM, hostile server escapes, Arabic through a pty |
| **Total** | **203** | |

Results:

| Run | Result | Output |
|---|---|---|
| root, with coverage | 203 passed, 0 failed, 0 skipped, 1 warning | `docs/test-output/pytest-root-coverage.txt` |
| unprivileged user (uid 996) | 203 passed, 0 failed, 0 skipped, 1 warning | `docs/test-output/pytest-nonroot.txt` |
| clean directory from the release zip | see `RELEASE_CHECK.txt` | |

The one warning is expected: `test_tls11_client_is_refused` builds a TLS 1.1 client on purpose, and
Python marks `TLSVersion.TLSv1_1` as deprecated.

The suite was also run three times in a row during development without a failure, to look for timing
flakiness in the timeout and signal tests.

## 2. Coverage (NFR-08: at least 85% lines for protocol, session and room)

| Module | Lines | Cover |
|---|---:|---:|
| protocol.py | 263 | **98%** |
| session.py | 265 | **94%** |
| room.py | 50 | **100%** |
| config.py | 124 | 98% |
| logging.py | 27 | 100% |
| server.py | 133 | 74% |
| client.py | 306 | 76% |
| total | 1172 | 88% |

`server.py` and `client.py` look lower because their `main()`/`serve()` paths run in subprocesses in
`test_cli_process.py`, which line coverage in the parent process does not count. Those paths are tested
there (exit codes, banners, signals, errors).

## 3. TLS report (FR-03, NFR-04, TC-07)

| Case | Expected | Result |
|---|---|---|
| Lab CA trusted, `localhost` | connects, TLS 1.2 or 1.3 | PASS |
| Server certificate from another CA | handshake fails, client exit 3 | PASS |
| Certificate for `rawiya-elsewhere.invalid`, client asks `localhost` | hostname mismatch, fails | PASS |
| Connect to `127.0.0.1` with a certificate whose SAN lacks it | fails | PASS |
| Client context loads only the lab CA | exactly 1 CA, no system roots | PASS |
| Server and client minimum version | TLS 1.2 | PASS |
| TLS 1.1-only client | refused by the server | PASS |
| Plaintext client to TLS server | gets no chat frame | PASS |
| TLS client to plaintext server | handshake fails | PASS |
| `--insecure-local` with a LAN address | refused, exit 2 | PASS |

## 4. Load report (TC-13, NFR-01, NFR-02, NFR-03)

Command: `python scripts/load_test.py` (defaults). Server in its own process, pinned to CPUs 0–1 with
`taskset` and limited to 2 GB of address space (`RLIMIT_AS`, stricter than 2 GB of RAM); the load
generator pinned to CPUs 2–3. 50 TLS clients over loopback, 20 CHAT/s in total for 60 s, every MESSAGE
timed from the moment its CHAT was written to the moment each of the 50 clients read it.

| Measure | Target | Result |
|---|---|---|
| Messages sent | 1200 (20/s × 60 s) | 1200 at 20.02/s |
| Deliveries | 60 000 (1200 × 50), no errors | 60 000, no errors |
| Delivery latency p50 / p95 / p99 / max | p95 ≤ 250 ms | 1.27 / **1.81** / 2.12 / 4.07 ms |
| ACK latency p50 / p95 | — | 1.29 / 1.77 ms |
| Server peak RSS (VmHWM) | ≤ 256 MB | **40.5 MB** |
| Server fds: before / with 50 clients / after all quit | back to baseline | 7 / 57 / 7 |
| 100 connect/disconnect cycles (half QUIT, half abrupt abort) | no leaked sockets | fds 7 → 7, 1 thread |
| Server exit on SIGINT after the run | 0 | 0 |

Every check in `docs/perf/load-results.json` → `checks` is PASS. Resident memory grew from 41 MB to
48 MB over the 100 reconnect cycles; the file descriptors and threads returned to baseline, and the
in-process test `test_nfr03_100_reconnects_leak_nothing` also checks that the asyncio task count returns
to baseline. The growth is the Python allocator keeping freed memory, well inside the 256 MB limit.

Limits of this measurement: it ran on loopback on a 4-vCPU, 16 GB host, with the server confined to 2
CPUs and 2 GB of address space rather than on a separate 2 vCPU / 2 GB machine.

## 5. Usage journey (FR-14, NFR-05, TC-01, TC-11)

`docs/journey-output.txt` was recorded with the real CLIs over TLS (`scripts/record_journey.py`):
three clients join, an Arabic message reaches all three, `/users` lists 3, an ANSI line is refused
locally, an unknown command stays local, `//` sends a line starting with `/`, `/help` prints the
commands, one client quits, one ends with EOF, the server stops on SIGINT; every exit code is 0 and
the server log has events but no message text.

Arabic in a real terminal: `test_nfr05_arabic_through_a_real_terminal` runs the client on a pseudo
terminal and checks the bytes printed are exactly the UTF-8 sent. Escape injection:
`test_tc11_escape_sequences_from_the_other_side_are_never_executed` uses a hostile TLS server that
sends ESC, CSI, BEL, OSC, C1 (0x9b) and U+202E in the sender and text fields; the client's stdout
contains none of those bytes, only their visible escapes.

## 6. Defects found and fixed during testing

1. **Writer starvation under bursts** (found by the slow-reader test). Frames already buffered were
   handled back to back without yielding to the event loop, so writer tasks could not drain; a fast
   but healthy client filled its own 64-frame queue and was cut off as a slow reader. Fix: yield after
   each handled message in the reader loop. Regression: `test_tc08_slow_reader_is_cut_only_itself`.
2. **SIGINT right after start-up** (found by repeated signal tests). The "listening" line was printed
   before the signal handlers were installed, so a very early Ctrl+C ended the process with 130.
   Fix: install the handlers first. Regression: `test_fr01_server_starts_prints_address_and_stops_on_sigint`,
   `test_tc12_signal_shuts_down_with_clients_connected`.
3. **Connection cap above the SRS** (found in review). `--max-connections` accepted up to 10 000; it
   now accepts 1–50 only. Regression: `test_bad_limits[max_connections-51]`,
   `test_fr01_bad_server_config_is_refused_cleanly` (`--max-connections 51`).

## 7. Not executed

| Item | Why |
|---|---|
| Windows (NFR-06) | Windows support is not claimed for 1.0.0; the SRS asks for a Windows test only if support is declared |
| Wireshark/tcpdump lesson (SRS §5, optional) | no capture tool on the build host; the guide is in `docs/CERTS.md`; plaintext/TLS behaviour is covered by tests |
| Separate physical 2 vCPU / 2 GB machine | approximated with CPU pinning and an address-space cap on this host (section 4) |
