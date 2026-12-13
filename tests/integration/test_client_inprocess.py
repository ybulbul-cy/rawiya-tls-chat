"""The client's own loops (input, receive, heartbeat) against a real server, in one process."""

from __future__ import annotations

import asyncio

from rawiya import protocol as p
from rawiya.client import EXIT_LOST, EXIT_OK, EXIT_REFUSED, ChatClient, ClientError
from rawiya.config import ClientConfig
from rawiya.server import make_server_tls_context
from tests.helpers import N1, N2, RawClient, fast_limits, run, running_server


def make(certs, port, name, **timeouts):
    cfg = ClientConfig.build("localhost", str(port), str(certs / "lab-ca.crt"), name, **timeouts)
    lines: list[str] = []
    return ChatClient(cfg, lines.append), lines


def test_client_session_commands_ack_and_eof(certs):
    async def go():
        async with running_server(certs) as srv:
            other = await RawClient.joined(srv, certs, N2)
            client, lines = make(certs, srv.address[1], N1)
            await client.connect()
            q: asyncio.Queue = asyncio.Queue()
            task = asyncio.create_task(client.run(q))
            for line in ("/help", "/users", "/what", "a\tb", "صباح النور", "//slash", ""):
                q.put_nowait(line + "\n")
            got = [await other.recv_type("MESSAGE") for _ in range(2)]
            assert [m["text"] for m in got] == ["صباح النور", "/slash"]
            await other.send(p.msg("CHAT", client_msg_id="5b0f9b5e-3f3c-4c1e-9b7a-2d6f0e1c4a77", text="reply"))
            await asyncio.sleep(0.3)
            q.put_nowait(None)  # EOF
            assert await asyncio.wait_for(task, 5) == EXIT_OK
            text = "\n".join(lines)
            assert "commands: /users" in text and "* online (2)" in text and "unknown command /what" in text
            assert "not sent:" in text and f"{N1}: صباح النور" in text and f"{N2}: reply" in text
            assert client.pending == {} and len(client.acked) == 2
            await asyncio.sleep(0.2)
            assert srv.room.nicknames() == [N2]
            await other.close()

    run(go())


def test_client_quit_command_and_server_shutdown(certs):
    async def go():
        async with running_server(certs) as srv:
            a, lines_a = make(certs, srv.address[1], N1)
            b, lines_b = make(certs, srv.address[1], N2)
            await a.connect()
            await b.connect()
            qa, qb = asyncio.Queue(), asyncio.Queue()
            ta, tb = asyncio.create_task(a.run(qa)), asyncio.create_task(b.run(qb))
            qa.put_nowait("/quit\n")
            assert await asyncio.wait_for(ta, 5) == EXIT_OK
            await asyncio.sleep(0.2)
            await srv.shutdown()
            assert await asyncio.wait_for(tb, 8) == EXIT_LOST
            assert any("connection closed by the server" in x for x in lines_b)
            assert any(f"{N1} left" in x for x in lines_b)

    run(go())


def test_client_answers_server_ping(certs):
    async def go():
        lim = fast_limits(idle_before_ping=0.3, pong_timeout=0.3)
        async with running_server(certs, lim) as srv:
            client, _ = make(certs, srv.address[1], N1)
            await client.connect()
            q: asyncio.Queue = asyncio.Queue()
            task = asyncio.create_task(client.run(q))
            await asyncio.sleep(1.5)  # several server PINGs, all answered
            assert srv.room.nicknames() == [N1]
            q.put_nowait("/quit\n")
            assert await asyncio.wait_for(task, 5) == EXIT_OK

    run(go())


def test_client_heartbeat_detects_dead_server(certs):
    """A server that greets and then goes silent (never answers PING) is detected by the client."""

    async def go():
        async def silent(reader, writer):
            hello = p.parse_payload(await p.read_frame(reader, 5))
            writer.write(p.encode_frame(p.msg("WELCOME", session_id="s" * 22, nickname=hello["nickname"],
                                              server_time=p.utc_now())))
            await writer.drain()
            await asyncio.sleep(5)
            writer.close()

        ctx = make_server_tls_context(str(certs / "server.crt"), str(certs / "server.key"))
        server = await asyncio.start_server(silent, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        client, lines = make(certs, port, N1, idle_before_ping=0.3, pong_timeout=0.3)
        await client.connect()
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        code = await asyncio.wait_for(client.run(asyncio.Queue()), 5)
        assert code == EXIT_LOST and loop.time() - t0 < 2.0
        assert any("server not responding" in x for x in lines)
        server.close()

    run(go())


def test_client_refused_and_bad_server_data(certs):
    async def go():
        async with running_server(certs, fast_limits(max_connections=1)) as srv:
            first, _ = make(certs, srv.address[1], N1)
            await first.connect()
            second, lines = make(certs, srv.address[1], N2)
            try:
                await second.connect()
                raise AssertionError("expected refusal")
            except ClientError as exc:
                assert exc.exit_code == EXIT_REFUSED and "SERVER_BUSY" in str(exc)
            await first.close()
            await second.close()

        async def garbage(reader, writer):
            await p.read_frame(reader, 5)
            writer.write(p.HEADER.pack(3) + b"[1]")
            await writer.drain()
            await asyncio.sleep(1)
            writer.close()

        ctx = make_server_tls_context(str(certs / "server.crt"), str(certs / "server.key"))
        server = await asyncio.start_server(garbage, "127.0.0.1", 0, ssl=ctx)
        client, _ = make(certs, server.sockets[0].getsockname()[1], N1)
        try:
            await client.connect()
            raise AssertionError("expected a protocol error")
        except p.ProtocolError as exc:
            assert exc.fatal
        await client.close()
        server.close()

    run(go())


def test_unconfirmed_messages_are_reported_not_resent(certs):
    async def go():
        async with running_server(certs) as srv:
            client, lines = make(certs, srv.address[1], N1)
            await client.connect()
            q: asyncio.Queue = asyncio.Queue()
            task = asyncio.create_task(client.run(q))
            await asyncio.sleep(0.1)
            client.pending["00000000-0000-4000-8000-000000000000"] = "lost in transit"
            q.put_nowait(None)
            await asyncio.wait_for(task, 5)
            assert any("1 message(s) were not confirmed" in x for x in lines)

    run(go())
