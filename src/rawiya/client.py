"""Terminal chat client.

Usage: python -m rawiya.client --host localhost --port <port> --ca lab-ca.crt --name <nickname>

Prints ``HH:MM sender: text``. Anything the other side sends is shown through ``safe_display``,
so control characters, ANSI escape sequences and bidi overrides are printed as visible
escapes and never act on the terminal. Commands: /help, /users, /quit (``//x`` sends "/x").
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import socket
import ssl
import sys
import threading
import time
import unicodedata
import uuid
from datetime import datetime
from typing import Any, Callable, Sequence

from . import __version__
from . import protocol as p
from .config import ClientConfig, ConfigError

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CONNECT = 3
EXIT_REFUSED = 4
EXIT_LOST = 5

HELP_TEXT = (
    "commands: /users  list who is online | /help  this help | /quit  leave the chat\n"
    "          start a line with // to send text that begins with /"
)


class ClientError(Exception):
    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Display safety


def _visible(ch: str) -> str:
    cp = ord(ch)
    return f"\\x{cp:02x}" if cp < 0x100 else f"\\u{cp:04x}"


def safe_display(text: str, limit: int = 4000) -> str:
    """Make untrusted text inert for a terminal.

    C0/C1 control characters (ESC, CR, LF, BEL, backspace...), DEL, line/paragraph
    separators and bidi embedding/override/isolate characters are replaced with visible
    ``\\xNN`` / ``\\uNNNN`` escapes. Ordinary letters, including Arabic, are kept as they are.
    """
    out = []
    for ch in text[:limit]:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp", "Cs") or ch in p.BIDI_CONTROLS:
            out.append(_visible(ch))
        else:
            out.append(ch)
    return "".join(out)


def clock_hhmm(iso_utc: str | None = None) -> str:
    """HH:MM in the local time zone (from a server UTC timestamp, or now)."""
    dt = p.parse_utc(iso_utc) if iso_utc else None
    if dt is None:
        return time.strftime("%H:%M")
    return dt.astimezone().strftime("%H:%M")


def format_event(obj: dict[str, Any]) -> str | None:
    t = obj["type"]
    if t == "MESSAGE":
        return f"{clock_hhmm(obj['sent_at'])} {safe_display(obj['sender'], 64)}: {safe_display(obj['text'])}"
    if t == "JOIN":
        return f"{clock_hhmm()} * {safe_display(obj['nickname'], 64)} joined"
    if t == "LEAVE":
        return f"{clock_hhmm()} * {safe_display(obj['nickname'], 64)} left"
    if t == "USERS_RESULT":
        names = [safe_display(n, 64) for n in obj["nicknames"][: p.MAX_USERS_IN_RESULT]]
        return f"* online ({len(names)}): {', '.join(names)}"
    if t == "ERROR":
        tail = " (disconnected)" if obj["fatal"] else ""
        return f"! {safe_display(obj['code'], 40)}: {safe_display(obj['message'], 300)}{tail}"
    return None


# ---------------------------------------------------------------------------
# Input handling


def parse_input_line(line: str) -> tuple[str, str | None]:
    """Classify one typed line: ('send', text) | ('users'|'help'|'quit', None) | ('error', msg) | ('skip', None)."""
    line = line.rstrip("\r\n")
    if line.strip() == "":
        return ("skip", None)
    if line.startswith("//"):
        line = line[1:]
    elif line.startswith("/"):
        cmd = line.strip().lower()
        if cmd in ("/users", "/help", "/quit"):
            return (cmd[1:], None)
        return ("error", f"unknown command {safe_display(line.split()[0], 40)} (type /help); nothing was sent")
    try:
        p.validate_text(line)
    except p.ProtocolError as exc:
        return ("error", f"not sent: {exc.message}")
    return ("send", line)


def make_client_tls_context(cafile: str) -> ssl.SSLContext:
    # Trusts only the given lab CA (system roots are not loaded); hostname checking stays on.
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


# ---------------------------------------------------------------------------
# Client


class ChatClient:
    def __init__(
        self,
        config: ClientConfig,
        out: Callable[[str], None],
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.config = config
        self.out = out
        self._ssl = ssl_context
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.nickname: str | None = None
        self.session_id: str | None = None
        self.pending: dict[str, str] = {}  # client_msg_id -> text, until ACK
        self.acked: dict[str, int] = {}
        self._last_rx = time.monotonic()
        self._pending_ping: str | None = None
        self._done = asyncio.Event()
        self.exit_code = EXIT_OK
        self._send_lock = asyncio.Lock()

    async def connect(self) -> None:
        cfg = self.config
        ctx = None
        if not cfg.insecure_local:
            ctx = self._ssl or make_client_tls_context(str(cfg.ca))
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(
                    cfg.host,
                    cfg.port,
                    ssl=ctx,
                    server_hostname=cfg.host if ctx else None,
                    ssl_handshake_timeout=cfg.connect_timeout if ctx else None,
                    limit=p.MAX_FRAME + 64,
                ),
                cfg.connect_timeout,
            )
        except ssl.SSLCertVerificationError as exc:
            raise ClientError(f"TLS certificate rejected: {exc.verify_message or exc.reason}", EXIT_CONNECT) from None
        except ssl.SSLError as exc:
            raise ClientError(f"TLS handshake failed: {exc.reason or exc}", EXIT_CONNECT) from None
        except TimeoutError:
            raise ClientError("connection timed out", EXIT_CONNECT) from None
        except (OSError, socket.gaierror) as exc:
            raise ClientError(f"cannot connect to {cfg.host}:{cfg.port}: {exc.strerror or exc}", EXIT_CONNECT) from None
        await self._send(p.msg("HELLO", nickname=cfg.name))
        obj = await self._recv(timeout=cfg.connect_timeout)
        if obj is None:
            raise ClientError("server closed the connection during the handshake", EXIT_LOST)
        if obj["type"] == "ERROR":
            self.out(format_event(obj) or "")
            raise ClientError(f"server refused: {obj['code']}", EXIT_REFUSED)
        if obj["type"] != "WELCOME":
            raise ClientError("unexpected reply to HELLO", EXIT_LOST)
        self.nickname = obj["nickname"]
        self.session_id = obj["session_id"]
        mode = "TLS" if ctx else "PLAINTEXT (insecure-local)"
        self.out(f"* connected as {self.nickname} over {mode}; type /help for commands")

    async def _send(self, message: dict[str, Any]) -> None:
        assert self.writer is not None
        async with self._send_lock:
            self.writer.write(p.encode_frame(message))
            await asyncio.wait_for(self.writer.drain(), 5.0)

    async def _recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        assert self.reader is not None
        coro = p.read_frame(self.reader, 10.0)
        payload = await (asyncio.wait_for(coro, timeout) if timeout else coro)
        if payload is None:
            return None
        self._last_rx = time.monotonic()
        return p.validate_server_message(p.parse_payload(payload))

    async def send_chat(self, text: str) -> str:
        msg_id = str(uuid.uuid4())
        self.pending[msg_id] = text
        await self._send(p.msg("CHAT", client_msg_id=msg_id, text=text))
        return msg_id

    async def request_users(self) -> None:
        await self._send(p.msg("USERS", request_id=secrets.token_hex(8)))

    async def quit(self) -> None:
        try:
            await self._send(p.msg("QUIT"))
        except (OSError, TimeoutError, ssl.SSLError):
            pass
        self._done.set()

    async def receive_loop(self) -> None:
        try:
            while not self._done.is_set():
                obj = await self._recv()
                if obj is None:
                    if not self._done.is_set():
                        self.out("! connection closed by the server")
                        self.exit_code = EXIT_LOST
                    break
                self._handle(obj)
                if obj["type"] == "ERROR" and obj["fatal"]:
                    self.exit_code = EXIT_REFUSED
                    break
        except p.ProtocolError as exc:
            self.out(f"! bad data from server ({exc.code}); disconnecting")
            self.exit_code = EXIT_LOST
        except (OSError, ssl.SSLError, asyncio.IncompleteReadError):
            if not self._done.is_set():
                self.out("! connection lost")
                self.exit_code = EXIT_LOST
        finally:
            self._done.set()

    def _handle(self, obj: dict[str, Any]) -> None:
        t = obj["type"]
        if t == "ACK":
            if self.pending.pop(obj["client_msg_id"], None) is not None:
                self.acked[obj["client_msg_id"]] = obj["server_seq"]
            return
        if t == "PING":
            asyncio.ensure_future(self._safe_send(p.msg("PONG", nonce=obj["nonce"])))
            return
        if t == "PONG":
            if self._pending_ping == obj["nonce"]:
                self._pending_ping = None
            return
        line = format_event(obj)
        if line is not None:
            self.out(line)

    async def _safe_send(self, message: dict[str, Any]) -> None:
        try:
            await self._send(message)
        except (OSError, TimeoutError, ssl.SSLError):
            self._done.set()

    async def heartbeat_loop(self) -> None:
        cfg = self.config
        while not self._done.is_set():
            idle = time.monotonic() - self._last_rx
            if idle < cfg.idle_before_ping:
                await asyncio.sleep(cfg.idle_before_ping - idle)
                continue
            nonce = secrets.token_urlsafe(12)
            self._pending_ping = nonce
            await self._safe_send(p.msg("PING", nonce=nonce))
            await asyncio.sleep(cfg.pong_timeout)
            if self._pending_ping == nonce and not self._done.is_set():
                self.out("! server not responding; disconnecting")
                self.exit_code = EXIT_LOST
                self._done.set()

    async def input_loop(self, lines: asyncio.Queue) -> None:
        while not self._done.is_set():
            line = await lines.get()
            if line is None:  # EOF on input ends the session
                await self.quit()
                return
            kind, value = parse_input_line(line)
            try:
                if kind == "send":
                    await self.send_chat(value)  # type: ignore[arg-type]
                elif kind == "users":
                    await self.request_users()
                elif kind == "help":
                    self.out(HELP_TEXT)
                elif kind == "quit":
                    await self.quit()
                    return
                elif kind == "error":
                    self.out(f"! {value}")
            except (OSError, TimeoutError, ssl.SSLError):
                self.out("! could not send; connection lost")
                self.exit_code = EXIT_LOST
                self._done.set()
                return

    async def run(self, lines: asyncio.Queue) -> int:
        tasks = [
            asyncio.create_task(self.receive_loop()),
            asyncio.create_task(self.input_loop(lines)),
            asyncio.create_task(self.heartbeat_loop()),
        ]
        try:
            await self._done.wait()
            # let a final frame (for example the server's reply to QUIT) arrive briefly
            await asyncio.wait([tasks[0]], timeout=1.0)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()
        if self.pending:
            self.out(f"! {len(self.pending)} message(s) were not confirmed by the server and were not resent")
        return self.exit_code

    async def close(self) -> None:
        if self.writer is None:
            return
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 5.0)
        except (OSError, TimeoutError, ssl.SSLError):
            self.writer.transport.abort()


# ---------------------------------------------------------------------------
# CLI


def _stdin_reader(loop: asyncio.AbstractEventLoop, lines: asyncio.Queue) -> None:
    """Blocking stdin reads live in this one daemon thread; the event loop never blocks on input."""
    stream = sys.stdin
    try:
        for line in stream:
            loop.call_soon_threadsafe(lines.put_nowait, line)
    except (OSError, ValueError):
        pass
    finally:
        try:
            loop.call_soon_threadsafe(lines.put_nowait, None)
        except RuntimeError:  # loop already closed
            pass


def _print_line(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


async def _amain(config: ClientConfig) -> int:
    client = ChatClient(config, _print_line)
    try:
        await client.connect()
    except ClientError as exc:
        print(f"error: {exc}", file=sys.stderr)
        await client.close()
        return exc.exit_code
    except p.ProtocolError as exc:
        print(f"error: bad data from server ({exc.code})", file=sys.stderr)
        await client.close()
        return EXIT_LOST
    lines: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    threading.Thread(target=_stdin_reader, args=(loop, lines), name="stdin", daemon=True).start()
    return await client.run(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rawiya.client", description="rawiya TLS chat client")
    ap.add_argument("--host", default="localhost", help="server host name (must match the certificate)")
    ap.add_argument("--port", required=True, help="server port")
    ap.add_argument("--ca", help="lab CA certificate to trust (PEM)")
    ap.add_argument("--name", required=True, help="nickname: 3-24 ASCII letters, digits or _")
    ap.add_argument("--insecure-local", action="store_true", help="plaintext to a loopback server (lesson only)")
    ap.add_argument("--version", action="version", version=f"rawiya {__version__}")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = ClientConfig.build(args.host, args.port, args.ca, args.name, args.insecure_local)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if config.insecure_local:
        print("WARNING: --insecure-local sends your messages unencrypted (loopback lesson only).", file=sys.stderr)
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):  # pragma: no cover
        pass
    try:
        return asyncio.run(_amain(config))
    except KeyboardInterrupt:
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
