"""TC-07 / FR-03 / NFR-04: trust only the lab CA, check the host name, TLS 1.2 or newer."""

from __future__ import annotations

import asyncio
import ssl

import pytest

from rawiya import protocol as p
from rawiya.client import ChatClient, ClientError, EXIT_CONNECT, make_client_tls_context
from rawiya.config import ClientConfig
from tests.helpers import N1, RawClient, run, running_server


def _client(certs_for_ca, port, host="localhost"):
    cfg = ClientConfig.build(host, str(port), str(certs_for_ca / "lab-ca.crt"), N1)
    lines: list[str] = []
    return ChatClient(cfg, lines.append), lines


def test_trusted_ca_and_hostname_connects_with_tls12_or_newer(certs):
    async def go():
        async with running_server(certs) as srv:
            c = await RawClient.joined(srv, certs, N1)
            sslobj = c.writer.get_extra_info("ssl_object")
            assert sslobj.version() in ("TLSv1.2", "TLSv1.3")
            assert sslobj.getpeercert()["subjectAltName"][0] == ("DNS", "localhost")
            await c.close()
            client, lines = _client(certs, srv.address[1])
            await client.connect()
            assert lines[-1].startswith(f"* connected as {N1} over TLS")
            await client.close()

    run(go())


def test_untrusted_ca_is_rejected(certs, foreign_certs):
    async def go():
        async with running_server(certs) as srv:
            client, _ = _client(foreign_certs, srv.address[1])  # trusts a different lab CA
            with pytest.raises(ClientError) as ei:
                await client.connect()
            assert ei.value.exit_code == EXIT_CONNECT and "certificate" in str(ei.value)
            await asyncio.sleep(0.1)
            assert len(srv.sessions) == 0 and len(srv.room) == 0

    run(go())


def test_hostname_mismatch_is_rejected(wrong_host_certs):
    async def go():
        async with running_server(wrong_host_certs) as srv:
            client, _ = _client(wrong_host_certs, srv.address[1])  # CA trusted, name is not localhost
            with pytest.raises(ClientError) as ei:
                await client.connect()
            assert "Hostname mismatch" in str(ei.value) or "hostname" in str(ei.value).lower()

    run(go())


def test_ip_name_not_in_certificate_is_rejected(wrong_host_certs):
    async def go():
        async with running_server(wrong_host_certs) as srv:
            client, _ = _client(wrong_host_certs, srv.address[1], host="127.0.0.1")
            with pytest.raises(ClientError):
                await client.connect()

    run(go())


def test_system_trust_store_is_not_used(certs):
    """A context built for the lab CA holds exactly one CA: public roots cannot vouch for a MITM."""
    ctx = make_client_tls_context(str(certs / "lab-ca.crt"))
    assert len(ctx.get_ca_certs()) == 1
    assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2


def test_server_context_floor_is_tls12(certs):
    from rawiya.server import make_server_tls_context

    ctx = make_server_tls_context(str(certs / "server.crt"), str(certs / "server.key"))
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2


def test_tls11_client_is_refused(certs):
    async def go():
        async with running_server(certs) as srv:
            ctx = make_client_tls_context(str(certs / "lab-ca.crt"))
            ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
            ctx.maximum_version = ssl.TLSVersion.TLSv1_1
            with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
                await asyncio.wait_for(
                    asyncio.open_connection("localhost", srv.address[1], ssl=ctx, server_hostname="localhost"), 5
                )

    run(go())


def test_plaintext_client_gets_nothing_from_tls_server(certs):
    async def go():
        async with running_server(certs) as srv:
            r, w = await asyncio.open_connection("127.0.0.1", srv.address[1])
            w.write(p.encode_frame(p.msg("HELLO", nickname=N1)))
            await w.drain()
            data = await asyncio.wait_for(r.read(4096), 12)
            assert b"WELCOME" not in data  # TLS alert or close, never a protocol reply
            w.close()
            await asyncio.sleep(0.1)
            assert len(srv.room) == 0

    run(go())


def test_tls_client_cannot_talk_to_plaintext_server():
    async def go():
        async with running_server(None) as srv:
            ctx = ssl.create_default_context()
            with pytest.raises((ssl.SSLError, ConnectionError, OSError, asyncio.TimeoutError)):
                await asyncio.wait_for(
                    asyncio.open_connection("localhost", srv.address[1], ssl=ctx, server_hostname="localhost"), 5
                )

    run(go())
