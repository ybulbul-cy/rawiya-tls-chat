"""In-process integration over real TLS sockets on localhost (ephemeral ports)."""

from __future__ import annotations

import asyncio
import io
import json
import uuid

import pytest

from rawiya import protocol as p
from tests.helpers import N1, N2, N3, RawClient, fast_limits, run, running_server


def cid() -> str:
    return str(uuid.uuid4())


def test_tc01_three_clients_arabic_message_and_ack(certs):
    """TC-01 / FR-02 / FR-05: one MESSAGE for everyone, correct ACK to the sender."""

    async def go():
        async with running_server(certs) as srv:
            c1 = await RawClient.joined(srv, certs, N1)
            c2 = await RawClient.joined(srv, certs, N2)
            c3 = await RawClient.joined(srv, certs, N3)
            await asyncio.sleep(0.1)
            text = "صباح الخير يا جماعة، هذه رسالة عربية ✓"
            mid = cid()
            await c1.send(p.msg("CHAT", client_msg_id=mid, text=text))
            got = []
            for c in (c1, c2, c3):
                m = await c.recv_type("MESSAGE")
                got.append(m)
            ack = await c1.recv_type("ACK")
            assert ack == p.msg("ACK", client_msg_id=mid, server_seq=got[0]["server_seq"])
            assert all(m == got[0] for m in got)
            assert got[0]["sender"] == N1 and got[0]["text"] == text and got[0]["client_msg_id"] == mid
            assert p.parse_utc(got[0]["sent_at"]) is not None
            for c in (c2, c3):  # exactly one message, no ACK for the others
                extra = await c.collect(0.3)
                assert [e["type"] for e in extra if e["type"] in ("MESSAGE", "ACK")] == []
            for c in (c1, c2, c3):
                await c.close()

    run(go())


def test_welcome_fields_and_unique_session_ids(certs):
    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.open(srv, certs)
            await a.send(p.msg("HELLO", nickname=N1))
            w1 = await a.recv_type("WELCOME")
            b = await RawClient.open(srv, certs)
            await b.send(p.msg("HELLO", nickname=N2))
            w2 = await b.recv_type("WELCOME")
            assert set(w1) == {"v", "type", "session_id", "nickname", "server_time"}
            assert w1["session_id"] != w2["session_id"] and len(w1["session_id"]) >= 20
            assert p.parse_utc(w1["server_time"]) is not None
            await a.close()
            await b.close()

    run(go())


def test_fr05_same_order_for_all_with_concurrent_senders(certs):
    async def go():
        lim = fast_limits(chat_rate_per_s=100, chat_burst=100)
        async with running_server(certs, lim) as srv:
            clients = [await RawClient.joined(srv, certs, n) for n in (N1, N2, N3)]
            await asyncio.sleep(0.1)
            for c in clients:
                await c.collect(0.1)

            async def blast(c, tag):
                for i in range(10):
                    await c.send(p.msg("CHAT", client_msg_id=cid(), text=f"{tag}-{i}"))

            await asyncio.gather(*(blast(c, n) for c, n in zip(clients, (N1, N2, N3))))
            seqs = []
            for c in clients:
                frames = await c.collect(1.0)
                seqs.append([(m["server_seq"], m["sender"], m["text"]) for m in frames if m["type"] == "MESSAGE"])
            assert len(seqs[0]) == 30
            assert seqs[0] == seqs[1] == seqs[2]
            numbers = [s for s, _, _ in seqs[0]]
            assert numbers == sorted(numbers) and len(set(numbers)) == 30
            for c in clients:
                await c.close()

    run(go())


def test_tc04_duplicate_nickname_any_case_then_retry(certs):
    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.joined(srv, certs, "Nadia_K7")
            b = await RawClient.open(srv, certs)
            await b.send(p.msg("HELLO", nickname="nADIA_k7"))
            e = await b.recv_type("ERROR")
            assert e["code"] == p.NICK_IN_USE and e["fatal"] is False
            await b.send(p.msg("HELLO", nickname=N2))  # still allowed to pick another name
            assert (await b.recv_type("WELCOME"))["nickname"] == N2
            await a.close()
            await b.close()

    run(go())


def test_reserved_and_invalid_nicknames_refused(certs):
    async def go():
        async with running_server(certs) as srv:
            c = await RawClient.open(srv, certs)
            for nick in ("Admin", "SERVER", "root"):
                await c.send(p.msg("HELLO", nickname=nick))
                e = await c.recv_type("ERROR")
                assert e["code"] == p.INVALID_MESSAGE and "reserved" in e["message"]
            await c.send(p.msg("HELLO", nickname="x"))
            assert (await c.recv_type("ERROR"))["code"] == p.INVALID_MESSAGE
            await c.close()

    run(go())


def test_tc05_chat_before_hello_and_spoofed_sender(certs):
    """TC-05 / FR-06: nothing before HELLO is accepted; sender always comes from the session."""

    async def go():
        async with running_server(certs) as srv:
            watcher = await RawClient.joined(srv, certs, N3)
            await watcher.collect(0.1)
            early = await RawClient.open(srv, certs)
            await early.send(p.msg("CHAT", client_msg_id=cid(), text="sneaky"))
            e = await early.recv_type("ERROR")
            assert e["code"] == p.INVALID_MESSAGE and not e["fatal"]
            await early.send(p.msg("USERS", request_id="r1"))
            assert (await early.recv_type("ERROR"))["code"] == p.INVALID_MESSAGE

            me = await RawClient.joined(srv, certs, N1)
            await me.send(p.msg("CHAT", client_msg_id=cid(), text="I am someone else", sender="selma_x9"))
            assert (await me.recv_type("ERROR"))["code"] == p.INVALID_MESSAGE
            await me.send(p.msg("MESSAGE", server_seq=99, sender=N3, text="fake", sent_at=p.utc_now(),
                                client_msg_id=cid()))
            assert (await me.recv_type("ERROR"))["code"] == p.INVALID_MESSAGE
            await me.send(p.msg("CHAT", client_msg_id=cid(), text="real one"))
            m = await watcher.recv_type("MESSAGE")
            assert m["sender"] == N1 and m["text"] == "real one"
            frames = await watcher.collect(0.3)
            assert not any(f.get("text") in ("sneaky", "fake", "I am someone else") for f in frames)
            for c in (watcher, early, me):
                await c.close()

    run(go())


def test_duplicate_hello_refused(certs):
    async def go():
        async with running_server(certs) as srv:
            c = await RawClient.joined(srv, certs, N1)
            await c.send(p.msg("HELLO", nickname=N2))
            e = await c.recv_type("ERROR")
            assert e["code"] == p.INVALID_MESSAGE and "already" in e["message"]
            await c.send(p.msg("USERS", request_id="r2"))
            assert (await c.recv_type("USERS_RESULT"))["nicknames"] == [N1]
            await c.close()

    run(go())


def test_tc06_resent_message_id_is_acked_not_rebroadcast(certs):
    """TC-06 / FR-07."""

    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.joined(srv, certs, N1)
            b = await RawClient.joined(srv, certs, N2)
            await a.collect(0.1)
            await b.collect(0.1)
            mid = cid()
            await a.send(p.msg("CHAT", client_msg_id=mid, text="once"))
            first = await a.recv_type("MESSAGE")
            ack1 = await a.recv_type("ACK")
            await a.send(p.msg("CHAT", client_msg_id=mid, text="once"))
            ack2 = await a.recv_type("ACK")
            assert ack1 == ack2 == p.msg("ACK", client_msg_id=mid, server_seq=first["server_seq"])
            await a.send(p.msg("CHAT", client_msg_id=mid.upper(), text="once"))  # same UUID, other case
            assert (await a.recv_type("ACK"))["server_seq"] == first["server_seq"]
            await a.send(p.msg("CHAT", client_msg_id=mid, text="changed"))
            e = await a.recv_type("ERROR")
            assert e["code"] == p.INVALID_MESSAGE and "different" in e["message"]
            frames = await b.collect(0.5)
            assert [f["text"] for f in frames if f["type"] == "MESSAGE"] == ["once"]
            await a.close()
            await b.close()

    run(go())


def test_fr08_fr09_users_join_leave_once_and_no_history(certs):
    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.joined(srv, certs, N1)
            await a.send(p.msg("CHAT", client_msg_id=cid(), text="before the others"))
            await a.recv_type("ACK", skip=("JOIN", "MESSAGE"))
            b = await RawClient.joined(srv, certs, N2)
            j = await a.recv_type("JOIN")
            assert j["nickname"] == N2
            await b.send(p.msg("USERS", request_id="who-1"))
            r = await b.recv_type("USERS_RESULT")
            assert r == p.msg("USERS_RESULT", request_id="who-1", nicknames=sorted([N1, N2]))
            seen_b = await b.collect(0.3)
            assert not any(f["type"] == "MESSAGE" for f in seen_b)  # no chat history for the newcomer
            b.abort()  # abrupt EOF / reset, no QUIT
            frames = await a.collect(1.0)
            leaves = [f for f in frames if f["type"] == "LEAVE"]
            assert len(leaves) == 1 and leaves[0]["nickname"] == N2
            await a.send(p.msg("USERS", request_id="who-2"))
            assert (await a.recv_type("USERS_RESULT"))["nicknames"] == [N1]
            assert len(srv.sessions) == 1 and srv.room.nicknames() == [N1]
            c = await RawClient.joined(srv, certs, N2)  # the name is free again
            await c.close()
            await a.close()

    run(go())


def test_quit_is_graceful_and_announced(certs):
    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.joined(srv, certs, N1)
            b = await RawClient.joined(srv, certs, N2)
            await a.collect(0.1)
            await b.send(p.msg("QUIT"))
            await b.expect_closed(3.0)
            leave = await a.recv_type("LEAVE")
            assert leave["nickname"] == N2
            await asyncio.sleep(0.1)
            assert len(srv.sessions) == 1
            await a.close()

    run(go())


@pytest.mark.parametrize(
    "raw,code",
    [
        (p.HEADER.pack(0), p.INVALID_FRAME),
        (p.HEADER.pack(8193) + b"x" * 64, p.INVALID_FRAME),
        (p.HEADER.pack(7) + b"[1,2,3]", p.INVALID_FRAME),
        (p.HEADER.pack(4) + b"\xff\xfe\xfd\xfc", p.INVALID_FRAME),
        (p.HEADER.pack(27) + b'{"v":2,"type":"HELLO","x":1', p.INVALID_FRAME),
        (p.encode_frame({"v": 2, "type": "HELLO", "nickname": "nadia_k7"}), p.PROTOCOL_VERSION_ERR),
    ],
)
def test_tc03_bad_frames_are_fatal_and_close(certs, raw, code):
    """TC-03 / FR-10: fatal ERROR then close; the server keeps serving others."""

    async def go():
        async with running_server(certs) as srv:
            other = await RawClient.joined(srv, certs, N3)
            c = await RawClient.joined(srv, certs, N1)
            await c.send_raw(raw)
            seen = await c.expect_closed(3.0)
            errs = [f for f in seen if f["type"] == "ERROR"]
            assert errs and errs[-1]["code"] == code and errs[-1]["fatal"] is True
            await other.send(p.msg("CHAT", client_msg_id=cid(), text="still here"))
            assert (await other.recv_type("MESSAGE", skip=("JOIN", "LEAVE")))["text"] == "still here"
            await other.close()

    run(go())


def test_text_limit_errors_are_not_fatal(certs):
    async def go():
        async with running_server(certs) as srv:
            c = await RawClient.joined(srv, certs, N1)
            for bad in ("x" * 1001, "", "\x1b[31mred", "two\nlines"):
                await c.send(p.msg("CHAT", client_msg_id=cid(), text=bad))
                e = await c.recv_type("ERROR")
                assert e["code"] == p.INVALID_MESSAGE and e["fatal"] is False
            await c.send(p.msg("CHAT", client_msg_id=cid(), text="ب" * 1000))
            assert len((await c.recv_type("MESSAGE"))["text"]) == 1000
            await c.close()

    run(go())


def test_eof_inside_frame_closes_session(certs):
    async def go():
        async with running_server(certs) as srv:
            a = await RawClient.joined(srv, certs, N1)
            b = await RawClient.joined(srv, certs, N2)
            await b.send_raw(p.encode_frame(p.msg("CHAT", client_msg_id=cid(), text="cut"))[:9])
            b.writer.write_eof() if b.writer.can_write_eof() else None
            await b.close()
            frames = await a.collect(1.0)
            assert [f["nickname"] for f in frames if f["type"] == "LEAVE"] == [N2]
            assert not any(f["type"] == "MESSAGE" for f in frames)
            await a.close()

    run(go())


def test_fr11_flood_is_limited_without_hurting_others(certs):
    """FR-11 / TC-08 (flood half): the flooder is throttled then cut off; others keep chatting."""

    async def go():
        lim = fast_limits(abuse_threshold=20, abuse_window=10.0)
        async with running_server(certs, lim) as srv:
            flood = await RawClient.joined(srv, certs, N1)
            calm = await RawClient.joined(srv, certs, N2)
            peer = await RawClient.joined(srv, certs, N3)
            await peer.collect(0.1)
            for i in range(15):
                await flood.send(p.msg("CHAT", client_msg_id=cid(), text=f"spam {i}"))
            frames = await flood.collect(0.5)
            acks = [f for f in frames if f["type"] == "ACK"]
            limited = [f for f in frames if f["type"] == "ERROR" and f["code"] == p.RATE_LIMIT]
            assert len(acks) == 10 and len(limited) == 5 and not any(f["fatal"] for f in limited)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            await calm.send(p.msg("CHAT", client_msg_id=cid(), text="calm message"))
            m = await peer.recv_type("MESSAGE", skip=("JOIN", "LEAVE", "MESSAGE"))
            while m["text"] != "calm message":
                m = await peer.recv_type("MESSAGE")
            assert loop.time() - t0 < 0.5
            for i in range(40):  # keep abusing: becomes fatal
                try:
                    await flood.send(p.msg("CHAT", client_msg_id=cid(), text=f"more {i}"))
                except (ConnectionError, OSError):
                    break
            seen = await flood.expect_closed(3.0)
            assert seen[-1]["type"] == "ERROR" and seen[-1]["code"] == p.RATE_LIMIT and seen[-1]["fatal"] is True
            await calm.send(p.msg("CHAT", client_msg_id=cid(), text="after the flood"))
            texts = [f.get("text") for f in await peer.collect(0.5)]
            assert "after the flood" in texts
            await calm.close()
            await peer.close()

    run(go())


def test_repeated_invalid_messages_become_fatal(certs):
    async def go():
        lim = fast_limits(abuse_threshold=5)
        async with running_server(certs, lim) as srv:
            c = await RawClient.joined(srv, certs, N1)
            for _ in range(5):
                await c.send(p.msg("TELEPORT"))
            seen = await c.expect_closed(3.0)
            assert seen[-1]["code"] == p.INVALID_MESSAGE and seen[-1]["fatal"] is True

    run(go())


def test_tc08_slow_reader_is_cut_only_itself(certs):
    """FR-13 / TC-08: a reader that never reads fills its queue and is disconnected alone."""

    async def go():
        lim = fast_limits(chat_rate_per_s=10000, chat_burst=10000, write_timeout=1.0)
        async with running_server(certs, lim) as srv:
            import socket

            slow_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            slow_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            slow_sock.setblocking(False)
            await asyncio.get_running_loop().sock_connect(slow_sock, ("127.0.0.1", srv.address[1]))
            from rawiya.client import make_client_tls_context

            ctx = make_client_tls_context(str(certs / "lab-ca.crt"))
            r, w = await asyncio.open_connection(sock=slow_sock, ssl=ctx, server_hostname="localhost")
            slow = RawClient(r, w)
            await slow.send(p.msg("HELLO", nickname=N3))
            await slow.recv_type("WELCOME")
            # from now on the slow client never reads
            talker = await RawClient.joined(srv, certs, N1)
            listener = await RawClient.joined(srv, certs, N2)
            received: list[str] = []

            async def listen():
                while True:
                    obj = await listener.recv(5.0)
                    if obj is None:
                        return
                    if obj["type"] == "MESSAGE":
                        received.append(obj["text"])
                    if obj["type"] == "LEAVE" and obj["nickname"] == N3:
                        received.append("<<slow left>>")

            async def drain_talker():  # the talker gets its own MESSAGE + ACK back: keep reading them
                while await talker.recv(10.0) is not None:
                    pass

            lt = asyncio.create_task(listen())
            dt = asyncio.create_task(drain_talker())
            big = "ق" * 1000  # ~2 KB per frame
            sent = 0
            for i in range(8000):
                await talker.send(p.msg("CHAT", client_msg_id=cid(), text=f"{i:04d}{big[:990]}"))
                sent += 1
                if "<<slow left>>" in received:
                    break
                if i % 50 == 0:
                    await asyncio.sleep(0.01)
            for _ in range(100):
                if "<<slow left>>" in received and len([x for x in received if x != "<<slow left>>"]) >= sent:
                    break
                await asyncio.sleep(0.05)
            lt.cancel()
            dt.cancel()
            assert "<<slow left>>" in received, "slow reader was not disconnected"
            msgs = [x for x in received if x != "<<slow left>>"]
            assert len(msgs) == sent  # the healthy listener lost nothing
            assert [m[:4] for m in msgs] == [f"{i:04d}" for i in range(sent)]
            assert N3 not in srv.room.nicknames()
            slow.abort()
            await talker.close()
            await listener.close()

    run(go())


def test_tc10_heartbeat_timeout_disconnects_silent_client(certs):
    async def go():
        lim = fast_limits(idle_before_ping=0.4, pong_timeout=0.4)
        async with running_server(certs, lim) as srv:
            mute = await RawClient.joined(srv, certs, N1)
            alive = await RawClient.joined(srv, certs, N2)
            loop = asyncio.get_running_loop()
            t0 = loop.time()

            async def answer_pings():
                while True:
                    obj = await alive.recv(5.0)
                    if obj is None:
                        return
                    if obj["type"] == "PING":
                        await alive.send(p.msg("PONG", nonce=obj["nonce"]))

            at = asyncio.create_task(answer_pings())
            seen = await mute.expect_closed(3.0)
            elapsed = loop.time() - t0
            assert any(f["type"] == "PING" for f in seen)
            assert 0.7 <= elapsed < 2.0, elapsed
            await asyncio.sleep(1.5)  # several ping rounds later the answering client is still there
            assert srv.room.nicknames() == [N2]
            at.cancel()
            await alive.close()

    run(go())


def test_client_ping_gets_pong(certs):
    async def go():
        async with running_server(certs) as srv:
            c = await RawClient.joined(srv, certs, N1)
            await c.send(p.msg("PING", nonce="abcdefgh12"))
            assert await c.recv_type("PONG") == p.msg("PONG", nonce="abcdefgh12")
            await c.close()

    run(go())


def test_hello_timeout(certs):
    async def go():
        lim = fast_limits(hello_timeout=0.5)
        async with running_server(certs, lim) as srv:
            c = await RawClient.open(srv, certs)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            seen = await c.expect_closed(3.0)
            assert seen[-1]["code"] == p.HELLO_TIMEOUT and seen[-1]["fatal"] is True
            assert loop.time() - t0 < 1.5
            await asyncio.sleep(0.1)
            assert len(srv.sessions) == 0

    run(go())


def test_slowloris_partial_frame_times_out(certs):
    async def go():
        lim = fast_limits(frame_read_timeout=0.5)
        async with running_server(certs, lim) as srv:
            c = await RawClient.joined(srv, certs, N1)
            await c.send_raw(p.encode_frame(p.msg("CHAT", client_msg_id=cid(), text="drip"))[:6])
            seen = await c.expect_closed(3.0)
            assert seen[-1]["code"] == p.INVALID_FRAME and seen[-1]["fatal"] is True

    run(go())


def test_connection_limit_server_busy(certs):
    async def go():
        lim = fast_limits(max_connections=3)
        async with running_server(certs, lim) as srv:
            cs = [await RawClient.joined(srv, certs, n) for n in (N1, N2, N3)]
            extra = await RawClient.open(srv, certs)
            seen = await extra.expect_closed(3.0)
            assert seen == [p.error_msg(p.SERVER_BUSY, "server is full; try later", True)]
            await cs[0].close()
            await asyncio.sleep(0.2)
            again = await RawClient.joined(srv, certs, "omar_v5")  # a slot is free again
            await again.close()
            for c in cs[1:]:
                await c.close()

    run(go())


def test_fr16_logs_have_events_but_no_text_or_keys(certs):
    async def go():
        buf = io.StringIO()
        secret_text = "SECRET-CHAT-" + uuid.uuid4().hex
        async with running_server(certs, fast_limits(abuse_threshold=3), log_stream=buf) as srv:
            a = await RawClient.joined(srv, certs, N1)
            await a.send(p.msg("CHAT", client_msg_id=cid(), text=secret_text))
            await a.recv_type("ACK", skip=("JOIN", "MESSAGE"))
            await a.send(p.msg("CHAT", client_msg_id=cid(), text=secret_text + "\x1b"))
            await a.recv_type("ERROR")
            await a.send_raw(p.HEADER.pack(9000))
            await a.expect_closed()
        log = buf.getvalue()
        events = [json.loads(line)["event"] for line in log.splitlines()]
        for ev in ("listening", "connect", "join", "client_error", "protocol_error", "leave", "disconnect",
                   "shutdown_done"):
            assert ev in events, ev
        assert secret_text not in log
        key_body = "".join(
            line for line in (certs / "server.key").read_text().splitlines() if not line.startswith("-----")
        )
        assert key_body[:40] not in log

    run(go())


def test_tc12_shutdown_closes_everything(certs):
    """TC-12 / FR-15 (in-process): no session, task or socket left after shutdown."""

    async def go():
        before = {t for t in asyncio.all_tasks()}
        async with running_server(certs) as srv:
            cs = [await RawClient.joined(srv, certs, n) for n in (N1, N2, N3)]
            half = await RawClient.open(srv, certs)  # connected but never said HELLO
            await asyncio.sleep(0.1)
            assert len(srv.sessions) == 4
        assert len(srv.sessions) == 0 and len(srv.room) == 0
        for c in cs + [half]:
            await c.expect_closed(3.0)
            await c.close()
        await asyncio.sleep(0.1)
        left = {t for t in asyncio.all_tasks()} - before - {asyncio.current_task()}
        assert not left, left
        assert not srv._server.is_serving()

    run(go())


def test_nfr03_100_reconnects_leak_nothing(certs):
    async def go():
        async with running_server(certs) as srv:
            base_tasks = len(asyncio.all_tasks())
            for i in range(100):
                c = await RawClient.joined(srv, certs, f"cycle_{i:03d}")
                if i % 2:
                    await c.send(p.msg("QUIT"))
                    await c.expect_closed()
                    await c.close()
                else:
                    c.abort()
            for _ in range(50):
                if not srv.sessions:
                    break
                await asyncio.sleep(0.05)
            assert len(srv.sessions) == 0 and len(srv.room) == 0
            assert len(asyncio.all_tasks()) <= base_tasks
            assert srv.stats["accepted"] == 100

    run(go())


def test_plaintext_lesson_mode_on_loopback():
    async def go():
        async with running_server(None) as srv:
            a = await RawClient.joined(srv, None, N1)
            await a.send(p.msg("CHAT", client_msg_id=cid(), text="plain on loopback"))
            assert (await a.recv_type("MESSAGE"))["text"] == "plain on loopback"
            await a.close()

    run(go())
