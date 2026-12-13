# Acceptance matrix — rawiya 1.0.0 (LAB NOTEBOOK TCP Chat)

Statuses follow SRS §10: NOT STARTED, IMPLEMENTED, PASS, FAIL, NOT EXECUTED.
A requirement is PASS only when every test listed for it ran and passed in this release.

Evidence files:
- `docs/test-output/pytest-root-coverage.txt` — full suite with coverage, as root: 203 passed
- `docs/test-output/pytest-nonroot.txt` — full suite as an unprivileged user: 203 passed
- `docs/perf/load-results.json` — 50-client load run (TC-13, NFR-01..03)
- `docs/journey-output.txt` — the README 3-client journey, recorded with the real CLIs over TLS
- `RELEASE_CHECK.txt` in the release folder — install and test from the source archive in a clean directory

Test ids are functions in `tests/` (file::function). `cf` = integration/test_chat_flow.py,
`cli` = integration/test_cli_process.py, `tls` = integration/test_tls.py,
`cin` = integration/test_client_inprocess.py, `up` = unit/test_protocol.py, `uc` = unit/test_config.py,
`urs` = unit/test_room_session.py, `ucl` = unit/test_client_logging.py, `uss` = unit/test_static_security.py.

## Functional requirements

| ID | Requirement | Implementation | Tests | Evidence | Status |
|---|---|---|---|---|---|
| FR-01 | Server starts with valid settings; bad config refused | `config.ServerConfig.build`, `server.serve/main` | cli::test_fr01_server_starts_prints_address_and_stops_on_sigint, cli::test_fr01_bad_server_config_is_refused_cleanly (8 cases), cli::test_fr01_loose_key_permissions_refused, cli::test_fr01_port_in_use_is_reported, uc::* (36) | pytest; banner `listening on 127.0.0.1:<port> (TLS)`; exit 2 / 3 with one-line errors | PASS |
| FR-02 | HELLO handshake, unique name | `session._hello_phase/_greet`, `room.claim` | cf::test_welcome_fields_and_unique_session_ids, cf::test_tc04_duplicate_nickname_any_case_then_retry, cf::test_reserved_and_invalid_nicknames_refused, cf::test_duplicate_hello_refused, cf::test_hello_timeout, cli::test_nick_in_use_exit_code, urs::test_claim_is_case_insensitive_and_release_frees_name | pytest | PASS |
| FR-03 | TLS; untrusted certificates refused | `server.make_server_tls_context`, `client.make_client_tls_context` | tls::* (9), cli::test_client_connection_errors_have_no_traceback | pytest; TEST_REPORT §3 | PASS |
| FR-04 | Frame encode/decode with partial and coalesced reads | `protocol.encode_frame/FrameDecoder/read_frame` | up::test_encode_decode_roundtrip_arabic, ::test_header_split_byte_by_byte, ::test_header_and_payload_in_separate_chunks, ::test_coalesced_frames_in_one_chunk, ::test_read_frame_two_frames_in_order, ::test_max_length_payload_accepted, ::test_read_frame_eof_inside_frame_is_error | pytest | PASS |
| FR-05 | Broadcast: 3 clients get one message in the same order | `room.publish_chat` (single `server_seq`) | cf::test_tc01_three_clients_arabic_message_and_ack, cf::test_fr05_same_order_for_all_with_concurrent_senders, urs::test_sequence_and_fan_out_order | pytest; load run 60 000 deliveries | PASS |
| FR-06 | Server identity: `sender` from the session | `protocol.C2S_FIELDS` (no sender), `room.publish_chat` | cf::test_tc05_chat_before_hello_and_spoofed_sender, up::test_sender_field_on_chat_is_refused, up::test_server_types_from_client_are_refused | pytest | PASS |
| FR-07 | ACK and idempotency | `session._handle_chat`, `DedupWindow` | cf::test_tc06_resent_message_id_is_acked_not_rebroadcast, urs::test_dedup_window_keeps_last_n, cin::test_unconfirmed_messages_are_reported_not_resent | pytest | PASS |
| FR-08 | User list: current names only | `room.nicknames`, USERS_RESULT | cf::test_fr08_fr09_users_join_leave_once_and_no_history, urs::test_nicknames_sorted_case_insensitively, cin::test_client_session_commands_ack_and_eof | pytest; journey `/users` | PASS |
| FR-09 | Join/leave once; clean-up on EOF | `room.announce_join/release`, `session._teardown` | cf::test_fr08_fr09_users_join_leave_once_and_no_history, cf::test_quit_is_graceful_and_announced, cf::test_eof_inside_frame_closes_session, cli::test_tc09_killed_client_leaves_and_is_cleaned_up, urs::test_release_broadcasts_leave_to_remaining_only | pytest | PASS |
| FR-10 | Validation without a crash | `protocol.parse_payload/validate_client_message` | cf::test_tc03_bad_frames_are_fatal_and_close (6 cases), cf::test_text_limit_errors_are_not_fatal, cf::test_repeated_invalid_messages_become_fatal, up::test_parse_payload_fatal_errors, ::test_parse_payload_deep_nesting_is_rejected_not_crash, ::test_text_limits, ::test_text_with_controls_or_bidi_overrides_refused | pytest; other clients keep working in each case | PASS |
| FR-11 | Rate limit a flood without hurting others | `session.TokenBucket`, abuse cut-off | cf::test_fr11_flood_is_limited_without_hurting_others, urs::test_token_bucket_burst_then_rate | pytest: 10 ACK + RATE_LIMIT, then fatal; the other client unaffected | PASS |
| FR-12 | Heartbeat disconnects an unresponsive client | `session._heartbeat`, `client.heartbeat_loop` | cf::test_tc10_heartbeat_timeout_disconnects_silent_client, cf::test_client_ping_gets_pong, cin::test_client_answers_server_ping, cin::test_client_heartbeat_detects_dead_server | pytest | PASS |
| FR-13 | Slow reader: only that client is cut | `session.send_frame` (64-frame queue), `_write_loop` (5 s) | cf::test_tc08_slow_reader_is_cut_only_itself, urs::test_full_member_does_not_block_others | pytest | PASS |
| FR-14 | CLI commands; unknown is local | `client.parse_input_line`, `ChatClient.input_loop` | cli::test_fr14_three_client_journey_and_commands, cin::test_client_session_commands_ack_and_eof, cin::test_client_quit_command_and_server_shutdown, ucl::test_parse_input_line | pytest; `docs/journey-output.txt` | PASS |
| FR-15 | Shutdown closes sockets and tasks | `server.ChatServer.shutdown`, signal handlers | cf::test_tc12_shutdown_closes_everything (task count), cli::test_tc12_signal_shuts_down_with_clients_connected (SIGINT, SIGTERM), cli::test_fr01_server_starts_prints_address_and_stops_on_sigint | pytest; load run exit 0 | PASS |
| FR-16 | Logs: events without message text or secrets | `logging.EventLog` (refuses content fields) | cf::test_fr16_logs_have_events_but_no_text_or_keys, ucl::test_event_log_is_json_and_refuses_content_fields, ucl::test_event_log_survives_closed_stream | pytest; journey server log | PASS |

## Non-functional requirements

| ID | Requirement | Implementation | Tests | Evidence | Status |
|---|---|---|---|---|---|
| NFR-01 | 50 connections, 20 msg/s, p95 ≤ 250 ms on 2 vCPU / 2 GB | asyncio server, synchronous dispatch | scripts/load_test.py (TC-13) | `docs/perf/load-results.json`: p95 1.81 ms, 60 000/60 000 delivered; server pinned to 2 CPUs and capped at 2 GB address space on a 4 vCPU host | PASS |
| NFR-02 | frame ≤ 8192, queue ≤ 64, peak RSS ≤ 256 MB | `protocol.MAX_FRAME`, `config.validate_limits`, output queue | up::test_bad_length_rejected_from_header_alone, up::test_encode_refuses_oversized_message, uc::test_bad_limits, cf::test_tc08_slow_reader_is_cut_only_itself, load run | VmHWM 40.5 MB under load | PASS |
| NFR-03 | No leaked tasks/sockets after 100 reconnects | `session._teardown` in `finally` | cf::test_nfr03_100_reconnects_leak_nothing (task count), load run reconnect phase (fd count, real process) | fds 7 → 7, tasks back to baseline | PASS |
| NFR-04 | TLS: hostname mismatch and untrusted CA blocked | client TLS context | tls::test_untrusted_ca_is_rejected, ::test_hostname_mismatch_is_rejected, ::test_ip_name_not_in_certificate_is_rejected, ::test_system_trust_store_is_not_used | pytest | PASS |
| NFR-05 | Arabic UTF-8 shows correctly in a terminal | UTF-8 framing, `safe_display` keeps letters and marks | cli::test_nfr05_arabic_through_a_real_terminal (pty), cf::test_tc01_three_clients_arabic_message_and_ack, up::test_arabic_with_normal_marks_accepted | pytest; journey output | PASS |
| NFR-06 | Install and run on Linux; Windows only if claimed | stdlib only, `pyproject.toml` | release check from the zip (new venv, unprivileged user, `pip install .`, full suite, CLI journey) | `RELEASE_CHECK.txt`; Windows not claimed, so no Windows test is required | PASS (Linux) |
| NFR-07 | No eval/pickle/shell, no escape injection, no public listen by default | AST-checked source, `safe_display`, server-side text check, `config.validate_bind_host` | uss::test_no_dangerous_calls_or_modules, uss::test_defaults_are_loopback_and_have_no_fixed_port, cli::test_tc11_escape_sequences_from_the_other_side_are_never_executed, ucl::test_safe_display, uc::test_wildcard_and_names_refused, uc::test_lan_needs_flag_and_private_address | pytest | PASS |
| NFR-08 | ≥ 85% line coverage for protocol/session/room, with negative cases | — | full suite with pytest-cov | protocol 98%, session 94%, room 100% | PASS |

## Test cases from SRS §8

| TC | Case | Tests | Status |
|---|---|---|---|
| TC-01 | 3 clients, Arabic message | cf::test_tc01_three_clients_arabic_message_and_ack, cli::test_fr14_three_client_journey_and_commands | PASS |
| TC-02 | Split header/payload, coalesced frames | up::test_header_split_byte_by_byte, ::test_header_and_payload_in_separate_chunks, ::test_coalesced_frames_in_one_chunk | PASS |
| TC-03 | Length 0/8193, JSON list, bad UTF-8 | cf::test_tc03_bad_frames_are_fatal_and_close | PASS |
| TC-04 | Same name in another case | cf::test_tc04_duplicate_nickname_any_case_then_retry | PASS |
| TC-05 | Sender spoof, CHAT before HELLO | cf::test_tc05_chat_before_hello_and_spoofed_sender | PASS |
| TC-06 | Resent client_msg_id | cf::test_tc06_resent_message_id_is_acked_not_rebroadcast | PASS |
| TC-07 | Untrusted certificate / hostname mismatch | tls::test_untrusted_ca_is_rejected, ::test_hostname_mismatch_is_rejected | PASS |
| TC-08 | Flood and slow reader | cf::test_fr11_flood_is_limited_without_hurting_others, cf::test_tc08_slow_reader_is_cut_only_itself | PASS |
| TC-09 | Client killed | cli::test_tc09_killed_client_leaves_and_is_cleaned_up | PASS |
| TC-10 | Heartbeat timeout | cf::test_tc10_heartbeat_timeout_disconnects_silent_client | PASS |
| TC-11 | ANSI input | cli::test_tc11_escape_sequences_from_the_other_side_are_never_executed, ucl::test_safe_display | PASS |
| TC-12 | SIGINT to the server | cli::test_tc12_signal_shuts_down_with_clients_connected, cf::test_tc12_shutdown_closes_everything | PASS |
| TC-13 | 50 connections, latency | scripts/load_test.py | PASS |

## Delivery gates (SRS §10)

| Gate | Evidence | Met |
|---|---|---|
| Runs from a clean environment per README | `RELEASE_CHECK.txt` | yes |
| Functional, negative and security tests pass | 203 passed as root and as an unprivileged user | yes |
| Real usage output checked | `docs/journey-output.txt`, pty and hostile-server tests | yes |
| No known blocking defect | three defects found during testing were fixed (TEST_REPORT §6) | yes |
| Documentation complete | README, SRS, PROTOCOL, ARCHITECTURE, CERTS, TEST_REPORT, this matrix, CHANGELOG | yes |
| Rebuildable source archive | `rawiya-1.0.0-src.zip`, `rawiya-1.0.0.bundle`, tag `v1.0.0`, SHA256SUMS | yes |

## Result

24 of 24 requirements PASS (16 FR, 8 NFR): **100% for the Linux scope of 1.0.0**.

Not executed, and not counted against the result because the SRS does not require them for this
release: a Windows run (support not claimed) and the optional Wireshark lesson (no capture tool on the
build host). NFR-01 was measured on loopback with the server confined to 2 CPUs and a 2 GB
address-space cap on a 4 vCPU host, not on a separate 2 vCPU / 2 GB machine.
