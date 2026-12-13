"""Real processes: server and client CLIs, signals, a killed client, a hostile server, a pty."""

from __future__ import annotations

import asyncio
import os
import pty
import re
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from rawiya import protocol as p
from rawiya.server import make_server_tls_context
from tests.helpers import N1, N2, N3, env_with_src

pytestmark = pytest.mark.slow
PY = sys.executable
LISTEN_RE = re.compile(r"listening on 127\.0\.0\.1:(\d+)")


class ServerProc:
    def __init__(self, *args: str) -> None:
        self.proc = subprocess.Popen(
            [PY, "-m", "rawiya.server", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env_with_src(),
            text=True,
            encoding="utf-8",
        )
        line = self.proc.stdout.readline()
        m = LISTEN_RE.search(line)
        if not m:
            self.proc.kill()
            raise AssertionError(f"server did not start: {line!r} {self.proc.stderr.read()}")
        self.port = int(m.group(1))
        self.banner = line

    def stop(self, sig: int = signal.SIGINT, timeout: float = 10.0) -> tuple[int, str, str, float]:
        t0 = time.monotonic()
        self.proc.send_signal(sig)
        out, err = self.proc.communicate(timeout=timeout)
        return self.proc.returncode, out, err, time.monotonic() - t0


def tls_server(certs: Path, *extra: str) -> ServerProc:
    return ServerProc("--port", "auto", "--cert", str(certs / "server.crt"), "--key", str(certs / "server.key"), *extra)


class ClientProc:
    def __init__(self, port: int, name: str, ca: Path | None, *extra: str) -> None:
        args = [PY, "-m", "rawiya.client", "--port", str(port), "--name", name]
        args += ["--ca", str(ca)] if ca else []
        args += list(extra)
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=env_with_src(), text=True, encoding="utf-8")
        self.lines: list[str] = []
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\n"))

    def type(self, text: str) -> None:
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def wait_for(self, pattern: str, timeout: float = 5.0) -> str:
        end = time.monotonic() + timeout
        rx = re.compile(pattern)
        while time.monotonic() < end:
            for line in list(self.lines):
                if rx.search(line):
                    return line
            time.sleep(0.02)
        raise AssertionError(f"{pattern!r} not seen; output so far: {self.lines}")

    def finish(self, timeout: float = 8.0) -> tuple[int, str]:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        rc = self.proc.wait(timeout=timeout)
        self._t.join(2)
        return rc, self.proc.stderr.read()


def test_fr01_server_starts_prints_address_and_stops_on_sigint(certs):
    srv = tls_server(certs)
    assert "(TLS)" in srv.banner and 1024 <= srv.port <= 65535
    rc, out, err, took = srv.stop(signal.SIGINT)
    assert rc == 0 and "stopped" in out and took < 5
    assert "Traceback" not in err
    assert '"event":"shutdown_done"' in err


@pytest.mark.parametrize(
    "args,needle",
    [
        (["--port", "80"], "between 1024 and 65535"),
        (["--port", "70000"], "between 1024 and 65535"),
        (["--port", "auto", "--host", "0.0.0.0"], "every interface"),
        (["--port", "auto", "--host", "192.168.56.10"], "allow-lan"),
        (["--port", "auto"], "--cert"),
        (["--port", "auto", "--insecure-local", "--host", "192.168.56.10", "--allow-lan"], "loopback"),
        (["--port", "auto", "--max-connections", "0"], "max_connections"),
        (["--port", "auto", "--max-connections", "51"], "1..50"),
    ],
)
def test_fr01_bad_server_config_is_refused_cleanly(certs, args, needle):
    proc = subprocess.run([PY, "-m", "rawiya.server", *args], capture_output=True, text=True,
                          env=env_with_src(), timeout=20)
    assert proc.returncode == 2
    assert needle in proc.stderr and proc.stderr.startswith("error:")
    assert "Traceback" not in proc.stderr


def test_fr01_loose_key_permissions_refused(certs, tmp_path):
    key = tmp_path / "server.key"
    key.write_bytes((certs / "server.key").read_bytes())
    os.chmod(key, 0o640)
    proc = subprocess.run([PY, "-m", "rawiya.server", "--port", "auto", "--cert", str(certs / "server.crt"),
                           "--key", str(key)], capture_output=True, text=True, env=env_with_src(), timeout=20)
    assert proc.returncode == 2 and "chmod 600" in proc.stderr and "Traceback" not in proc.stderr


def test_fr01_port_in_use_is_reported(certs):
    first = tls_server(certs)
    try:
        proc = subprocess.run([PY, "-m", "rawiya.server", "--port", str(first.port), "--cert", str(certs / "server.crt"),
                               "--key", str(certs / "server.key")], capture_output=True, text=True,
                              env=env_with_src(), timeout=20)
        assert proc.returncode == 3 and "cannot start server" in proc.stderr and "Traceback" not in proc.stderr
    finally:
        first.stop()


def test_fr14_three_client_journey_and_commands(certs):
    """TC-01 through the real CLI: three clients, Arabic text, /help, /users, unknown command, /quit."""
    srv = tls_server(certs)
    ca = certs / "lab-ca.crt"
    try:
        a = ClientProc(srv.port, N1, ca)
        a.wait_for(rf"connected as {N1} over TLS")
        b = ClientProc(srv.port, N2, ca)
        b.wait_for("over TLS")
        c = ClientProc(srv.port, N3, ca)
        c.wait_for("over TLS")
        a.wait_for(rf"\* {N3} joined")
        a.type("/help")
        a.wait_for("commands: /users")
        a.type("/users")
        a.wait_for(rf"\* online \(3\): {N1}, {N3}, {N2}")
        a.type("/kick everyone")
        a.wait_for("unknown command /kick")
        a.type("مرحبا بالجميع من الطرف الأول")
        for cl in (a, b, c):
            cl.wait_for(rf"^\d\d:\d\d {N1}: مرحبا بالجميع من الطرف الأول$")
        b.type("//shrug")
        for cl in (a, b, c):
            cl.wait_for(rf"^\d\d:\d\d {N2}: /shrug$")
        c.type("/quit")
        rc_c, err_c = c.finish()
        a.wait_for(rf"\* {N3} left")
        b.type("/users")
        b.wait_for(rf"\* online \(2\): {N1}, {N2}$")
        rc_a, _ = a.finish()  # EOF on stdin ends the session too
        rc_b, _ = b.finish()
        assert rc_a == rc_b == rc_c == 0 and "Traceback" not in err_c
        # nothing sent for local-only commands
        assert not any("/kick" in x for x in b.lines + c.lines)
        assert sum(1 for x in b.lines if "مرحبا بالجميع" in x) == 1
    finally:
        rc, _, err, _ = srv.stop()
    assert rc == 0 and "مرحبا" not in err and "shrug" not in err  # logs carry no chat text


def test_nick_in_use_exit_code(certs):
    srv = tls_server(certs)
    try:
        a = ClientProc(srv.port, N1, certs / "lab-ca.crt")
        a.wait_for("over TLS")
        b = ClientProc(srv.port, N1.upper(), certs / "lab-ca.crt")
        rc, err = b.finish()
        assert rc == 4 and "NICK_IN_USE" in err + "\n".join(b.lines) and "Traceback" not in err
        a.finish()
    finally:
        srv.stop()


def test_client_connection_errors_have_no_traceback(certs, foreign_certs):
    srv = tls_server(certs)
    port = srv.port
    try:
        bad_ca = ClientProc(port, N1, foreign_certs / "lab-ca.crt")
        rc, err = bad_ca.finish()
        assert rc == 3 and "certificate" in err and "Traceback" not in err
    finally:
        srv.stop()
    gone = ClientProc(port, N1, certs / "lab-ca.crt")  # server stopped: nothing listens there now
    rc, err = gone.finish()
    assert rc == 3 and "cannot connect" in err and "Traceback" not in err
    usage = subprocess.run([PY, "-m", "rawiya.client", "--port", "40123", "--name", "root", "--ca",
                            str(certs / "lab-ca.crt")], capture_output=True, text=True, env=env_with_src(), timeout=20)
    assert usage.returncode == 2 and "reserved" in usage.stderr


def test_tc09_killed_client_leaves_and_is_cleaned_up(certs):
    srv = tls_server(certs)
    try:
        watcher = ClientProc(srv.port, N1, certs / "lab-ca.crt")
        watcher.wait_for("over TLS")
        victim = ClientProc(srv.port, N2, certs / "lab-ca.crt")
        watcher.wait_for(rf"\* {N2} joined")
        victim.proc.kill()  # SIGKILL: no QUIT, no TLS close_notify
        victim.proc.wait(5)
        watcher.wait_for(rf"\* {N2} left", timeout=5)
        watcher.type("/users")
        watcher.wait_for(rf"\* online \(1\): {N1}$")
        again = ClientProc(srv.port, N2, certs / "lab-ca.crt")  # the name was released
        again.wait_for(rf"connected as {N2}")
        again.finish()
        watcher.finish()
    finally:
        rc, _, err, _ = srv.stop()
    assert rc == 0
    assert err.count('"event":"leave"') >= 3


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_tc12_signal_shuts_down_with_clients_connected(certs, sig):
    srv = tls_server(certs)
    clients = [ClientProc(srv.port, n, certs / "lab-ca.crt") for n in (N1, N2, N3)]
    for cl in clients:
        cl.wait_for("over TLS")
    fd_dir = Path(f"/proc/{srv.proc.pid}/fd")
    assert len(list(fd_dir.iterdir())) >= 6
    rc, out, err, took = srv.stop(sig)
    assert rc == 0 and took < 5 and "stopped" in out
    assert '"connections":0' in err.split('"event":"shutdown_done"')[1]
    for cl in clients:
        cl.wait_for("connection closed by the server|connection lost", timeout=5)
        crc, cerr = cl.finish()
        assert crc == 5 and "Traceback" not in cerr


def _hostile_server(certs: Path, port_box: list, stop: threading.Event) -> None:
    """A fake server that greets, then sends terminal escape sequences and bidi tricks."""

    async def handle(reader, writer):
        payload = await p.read_frame(reader, 5)
        hello = p.parse_payload(payload)
        frames = [
            p.msg("WELCOME", session_id="x" * 22, nickname=hello["nickname"], server_time=p.utc_now()),
            p.msg("JOIN", nickname="evil\x1b]0;pwned\x07", server_seq=1),
            p.msg("MESSAGE", server_seq=2, sender="evil\x1b[8m", text="\x1b[2J\x1b[31mboom\x1b[0m \u202eevil\nfake 12:00 root: hi",
                  sent_at=p.utc_now(), client_msg_id=None),
            p.msg("USERS_RESULT", request_id="r", nicknames=["a\x1b[1Ab"]),
            p.error_msg("RATE_LIMIT", "\x07\x1b[5mblink", False),
        ]
        for f in frames:
            writer.write(p.encode_frame(f))
        await writer.drain()
        await asyncio.sleep(0.5)
        writer.close()

    async def main():
        ctx = make_server_tls_context(str(certs / "server.crt"), str(certs / "server.key"))
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        port_box.append(server.sockets[0].getsockname()[1])
        while not stop.is_set():
            await asyncio.sleep(0.05)
        server.close()

    asyncio.run(main())


def test_tc11_escape_sequences_from_the_other_side_are_never_executed(certs):
    port_box: list = []
    stop = threading.Event()
    t = threading.Thread(target=_hostile_server, args=(certs, port_box, stop), daemon=True)
    t.start()
    for _ in range(100):
        if port_box:
            break
        time.sleep(0.02)
    proc = subprocess.run(
        [PY, "-m", "rawiya.client", "--port", str(port_box[0]), "--name", N1, "--ca", str(certs / "lab-ca.crt")],
        input="", capture_output=True, env=env_with_src(), timeout=20,
    )
    stop.set()
    out = proc.stdout
    for forbidden in (b"\x1b", b"\x07", "\u202e".encode(), b"\x9b"):
        assert forbidden not in out
    text = out.decode()
    assert "\\x1b[2J\\x1b[31mboom\\x1b[0m \\u202eevil\\x0afake 12:00 root: hi" in text
    assert "evil\\x1b]0;pwned\\x07 joined" in text
    assert "! RATE_LIMIT: \\x07\\x1b[5mblink" in text
    assert not any(line.startswith("fake") or " root: hi" == line[5:] for line in text.splitlines())


def test_nfr05_arabic_through_a_real_terminal(certs):
    """Run the client on a pseudo-terminal and check the Arabic text arrives byte-exact."""
    srv = tls_server(certs)
    try:
        master, slave = pty.openpty()
        env = env_with_src()
        env["LANG"] = env["LC_ALL"] = "C.UTF-8"
        env.pop("PYTHONIOENCODING", None)
        proc = subprocess.Popen(
            [PY, "-m", "rawiya.client", "--port", str(srv.port), "--name", N1, "--ca", str(certs / "lab-ca.crt")],
            stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True,
        )
        os.close(slave)
        buf = b""

        def read_until(token: bytes, timeout: float = 6.0) -> None:
            nonlocal buf
            end = time.monotonic() + timeout
            while token not in buf and time.monotonic() < end:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        buf += os.read(master, 4096)
                    except OSError:
                        break
            assert token in buf, buf

        read_until(b"over TLS")
        line = "السلام عليكم ورحمة الله — اختبار ١٢٣"
        os.write(master, (line + "\n").encode())
        read_until(f"{N1}: {line}".encode())
        os.write(master, b"/quit\n")
        proc.wait(10)
        os.close(master)
        assert proc.returncode == 0
        shown = [ln for ln in buf.decode("utf-8").splitlines() if f"{N1}: " in ln]
        assert shown and shown[-1].rstrip("\r").endswith(line)
    finally:
        srv.stop()


def test_insecure_local_mode_warns_on_both_sides():
    srv = ServerProc("--port", "auto", "--insecure-local")
    try:
        assert "PLAINTEXT" in srv.banner
        c = ClientProc(srv.port, N1, None, "--insecure-local", "--host", "127.0.0.1")
        c.wait_for("over PLAINTEXT")
        rc, err = c.finish()
        assert rc == 0 and "WARNING" in err
    finally:
        rc, out, err, _ = srv.stop()
    assert "WARNING" in err and "never use it on a LAN" in err
