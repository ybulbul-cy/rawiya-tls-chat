"""Shared test helpers: certificates, an in-process server and a raw protocol client."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Any, AsyncIterator

from rawiya import protocol as p
from rawiya.client import make_client_tls_context
from rawiya.config import ServerConfig
from rawiya.logging import EventLog
from rawiya.server import ChatServer

ROOT = Path(__file__).resolve().parents[1]
CERT_SCRIPT = ROOT / "scripts" / "make_lab_certs.py"
HOST = "localhost"

# Non-obvious nicknames used across the tests (no alice/bob/admin defaults).
N1, N2, N3 = "nadia_k7", "tariq_q2", "selma_x9"


def make_certs(out: Path, *sans: str) -> Path:
    args = [sys.executable, str(CERT_SCRIPT), "--out", str(out)]
    for s in sans:
        args += ["--san", s]
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
    return out


def fast_limits(**overrides: Any) -> p.Limits:
    base = dict(hello_timeout=2.0, idle_before_ping=30.0, pong_timeout=10.0, close_timeout=2.0)
    base.update(overrides)
    return p.Limits(**base)


@contextlib.asynccontextmanager
async def running_server(
    certs: Path | None, limits: p.Limits | None = None, log_stream: io.StringIO | None = None
) -> AsyncIterator[ChatServer]:
    if certs is None:
        cfg = ServerConfig.build("127.0.0.1", "auto", None, None, insecure_local=True, limits=limits or fast_limits())
    else:
        cfg = ServerConfig.build(
            "127.0.0.1", "auto", str(certs / "server.crt"), str(certs / "server.key"), limits=limits or fast_limits()
        )
    log = EventLog(stream=log_stream if log_stream is not None else io.StringIO(), level="debug")
    server = ChatServer(cfg, log)
    await server.start()
    try:
        yield server
    finally:
        await server.shutdown()


class RawClient:
    """Speaks the wire protocol directly, so tests can send anything, including garbage."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def open(
        cls, server: ChatServer, certs: Path | None, ctx: ssl.SSLContext | None = None, **sock_kw: Any
    ) -> "RawClient":
        port = server.address[1]
        if certs is None and ctx is None:
            r, w = await asyncio.open_connection("127.0.0.1", port, **sock_kw)
        else:
            ctx = ctx or make_client_tls_context(str(certs / "lab-ca.crt"))
            r, w = await asyncio.open_connection(HOST, port, ssl=ctx, server_hostname=HOST, **sock_kw)
        return cls(r, w)

    @classmethod
    async def joined(cls, server: ChatServer, certs: Path | None, nick: str) -> "RawClient":
        c = await cls.open(server, certs)
        await c.send(p.msg("HELLO", nickname=nick))
        w = await c.recv_type("WELCOME")
        assert w["nickname"] == nick
        return c

    async def send(self, obj: dict[str, Any]) -> None:
        await self.send_raw(p.encode_frame(obj))

    async def send_raw(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def send_payload(self, payload: bytes) -> None:
        await self.send_raw(p.HEADER.pack(len(payload)) + payload)

    async def recv(self, timeout: float = 3.0) -> dict[str, Any] | None:
        payload = await asyncio.wait_for(p.read_frame(self.reader, 10.0), timeout)
        if payload is None:
            return None
        return json.loads(payload)

    async def recv_type(self, mtype: str, timeout: float = 3.0, skip: tuple[str, ...] = ("JOIN", "LEAVE", "PING")) -> dict:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            obj = await self.recv(max(0.01, end - loop.time()))
            assert obj is not None, f"connection closed while waiting for {mtype}"
            if obj["type"] == mtype:
                return obj
            assert obj["type"] in skip, f"expected {mtype}, got {obj}"

    async def collect(self, seconds: float) -> list[dict]:
        out: list[dict] = []
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while True:
            remaining = end - loop.time()
            if remaining <= 0:
                return out
            try:
                obj = await self.recv(remaining)
            except (TimeoutError, asyncio.TimeoutError):
                return out
            if obj is None:
                out.append({"type": "__EOF__"})
                return out
            out.append(obj)

    async def expect_closed(self, timeout: float = 3.0) -> list[dict]:
        """Read until EOF; return the frames seen before it. Fails if still open after timeout."""
        seen: list[dict] = []
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            try:
                obj = await self.recv(max(0.01, end - loop.time()))
            except (ConnectionError, ssl.SSLError, p.FrameError):
                return seen
            except (TimeoutError, asyncio.TimeoutError):
                raise AssertionError(f"connection still open after {timeout}s; saw {seen}") from None
            if obj is None:
                return seen
            seen.append(obj)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 2.0)

    def abort(self) -> None:
        self.writer.transport.abort()


def run(coro):
    return asyncio.run(coro)


def env_with_src() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["TZ"] = "UTC"
    return env
