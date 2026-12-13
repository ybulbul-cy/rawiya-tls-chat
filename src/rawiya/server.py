"""Chat server: accepts TLS (or explicit loopback-only plaintext) connections.

Usage: python -m rawiya.server --host 127.0.0.1 --port auto --cert lab.crt --key lab.key
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import ssl
import sys
from typing import Sequence

from . import __version__
from . import protocol as p
from .config import ConfigError, ServerConfig
from .logging import EventLog
from .room import Room
from .session import Session

TLS_HANDSHAKE_TIMEOUT = 10.0


def make_server_tls_context(cert: str, key: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.options |= ssl.OP_NO_COMPRESSION
    ctx.load_cert_chain(certfile=cert, keyfile=key)
    return ctx


class ChatServer:
    def __init__(self, config: ServerConfig, log: EventLog | None = None) -> None:
        self.config = config
        self.limits = config.limits
        self.log = log or EventLog(level=config.log_level)
        self.room = Room()
        self.sessions: set[Session] = set()
        self._session_tasks: set[asyncio.Task] = set()
        self._server: asyncio.base_events.Server | None = None
        self._stopping = False
        self.address: tuple[str, int] | None = None
        self.stats = {"accepted": 0, "busy_refused": 0}

    @property
    def tls(self) -> bool:
        return not self.config.insecure_local

    async def start(self) -> tuple[str, int]:
        ssl_ctx = None
        if self.tls:
            ssl_ctx = make_server_tls_context(str(self.config.cert), str(self.config.key))
        self._server = await asyncio.start_server(
            self._on_connect,
            host=self.config.host,
            port=self.config.port,
            ssl=ssl_ctx,
            ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT if ssl_ctx else None,
            limit=self.limits.max_frame + 64,
            reuse_address=True,
        )
        sock = self._server.sockets[0]
        host, port = sock.getsockname()[:2]
        self.address = (host, port)
        self.log.event("listening", host=host, port=port, tls=self.tls)
        return self.address

    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        transport = writer.transport
        transport.set_write_buffer_limits(high=64 * 1024)
        if self._stopping or len(self.sessions) >= self.limits.max_connections:
            self.stats["busy_refused"] += 1
            self.log.event("server_busy", "warning", connections=len(self.sessions))
            try:
                writer.write(p.encode_frame(p.error_msg(p.SERVER_BUSY, "server is full; try later", True)))
                await asyncio.wait_for(writer.drain(), self.limits.write_timeout)
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), self.limits.close_timeout)
            except Exception:
                transport.abort()
            return
        self.stats["accepted"] += 1
        session = Session(reader, writer, self.room, self.limits, self.log)
        self.sessions.add(session)
        task = asyncio.current_task()
        if task is not None:
            self._session_tasks.add(task)
        try:
            await session.run()
        except Exception as exc:  # pragma: no cover - last-resort guard; one client never stops the server
            self.log.event("session_crash", "error", session=session.log_id, error=type(exc).__name__)
            transport.abort()
        finally:
            self.sessions.discard(session)
            if task is not None:
                self._session_tasks.discard(task)

    async def shutdown(self) -> None:
        """Stop accepting, close every session (each flushes for up to close_timeout), wait for all."""
        if self._stopping:
            return
        self._stopping = True
        self.log.event("shutdown_begin", connections=len(self.sessions))
        if self._server is not None:
            self._server.close()
        for session in list(self.sessions):
            session.request_close("server_shutdown", graceful=True)
        pending = list(self._session_tasks)
        if pending:
            await asyncio.wait(pending, timeout=self.limits.close_timeout * 3)
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), self.limits.close_timeout)
            except TimeoutError:  # pragma: no cover - defensive
                if hasattr(self._server, "abort_clients"):
                    self._server.abort_clients()
        self.log.event("shutdown_done", connections=len(self.sessions))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rawiya.server", description="rawiya TLS chat server")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", required=True, help="1024-65535, or 'auto' for a random free port")
    ap.add_argument("--cert", help="server certificate (PEM, chain)")
    ap.add_argument("--key", help="server private key (PEM, mode 600)")
    ap.add_argument("--insecure-local", action="store_true", help="plaintext on loopback only, for the lesson")
    ap.add_argument("--allow-lan", action="store_true", help="allow a private LAN address (authorised lab only)")
    ap.add_argument("--max-connections", type=int, default=p.Limits.max_connections,
                    help="1-50 (default 50)")
    ap.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    ap.add_argument("--version", action="version", version=f"rawiya {__version__}")
    return ap


async def serve(config: ServerConfig, ready_out=sys.stdout) -> int:
    server = ChatServer(config)
    try:
        host, port = await server.start()
    except (OSError, ssl.SSLError) as exc:
        print(f"error: cannot start server: {exc.strerror if isinstance(exc, OSError) and exc.strerror else exc}",
              file=sys.stderr)
        return 3
    # Signal handlers go in before the ready line, so a signal sent right after start-up still
    # takes the clean shutdown path.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover - non-POSIX
            pass
    mode = "TLS" if server.tls else "PLAINTEXT (insecure, loopback lesson only)"
    if not server.tls:
        print("WARNING: --insecure-local sends chat text unencrypted; never use it on a LAN.", file=sys.stderr)
    print(f"rawiya server listening on {host}:{port} ({mode})", file=ready_out, flush=True)
    await stop.wait()
    await server.shutdown()
    print("rawiya server stopped", file=ready_out, flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        limits = p.Limits(max_connections=args.max_connections)
        config = ServerConfig.build(
            host=args.host,
            port=args.port,
            cert=args.cert,
            key=args.key,
            insecure_local=args.insecure_local,
            allow_lan=args.allow_lan,
            limits=limits,
            log_level=args.log_level,
        )
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        return asyncio.run(serve(config))
    except ssl.SSLError as exc:
        print(f"error: TLS setup failed: {exc.reason or exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:  # pragma: no cover - signal handler normally wins
        return 130


if __name__ == "__main__":
    sys.exit(main())
