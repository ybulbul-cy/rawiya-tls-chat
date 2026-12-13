#!/usr/bin/env python3
"""Record a 3-client journey with the real CLIs over TLS and write it to docs/journey-output.txt.

    python scripts/record_journey.py [--out docs/journey-output.txt]

Everything here is synthetic: fresh lab certificates in a temp folder, a random port, test
nicknames. The clocks print in UTC (TZ=UTC) so the transcript does not reveal a local zone.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


class Proc:
    def __init__(self, args: list[str], env: dict[str, str]) -> None:
        self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env, text=True, encoding="utf-8")
        self.out: list[str] = []
        self.err: list[str] = []
        threading.Thread(target=self._pump, args=(self.p.stdout, self.out), daemon=True).start()
        threading.Thread(target=self._pump, args=(self.p.stderr, self.err), daemon=True).start()

    @staticmethod
    def _pump(stream, sink: list[str]) -> None:
        for line in stream:
            sink.append(line.rstrip("\n"))

    def wait_for(self, pattern: str, timeout: float = 8.0) -> str:
        rx, end = re.compile(pattern), time.monotonic() + timeout
        while time.monotonic() < end:
            for line in list(self.out):
                if rx.search(line):
                    return line
            time.sleep(0.02)
        raise SystemExit(f"timed out waiting for {pattern!r}; got {self.out} / {self.err}")

    def type(self, text: str) -> None:
        self.p.stdin.write(text + "\n")
        self.p.stdin.flush()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "journey-output.txt")
    args = ap.parse_args()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), TZ="UTC", PYTHONIOENCODING="utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="rawiya-journey-"))
    pki = tmp / "pki"
    subprocess.run([PY, str(ROOT / "scripts" / "make_lab_certs.py"), "--out", str(pki)], check=True,
                   stdout=subprocess.DEVNULL)
    server = Proc([PY, "-m", "rawiya.server", "--port", "auto", "--cert", str(pki / "server.crt"),
                   "--key", str(pki / "server.key")], env)
    banner = server.wait_for(r"listening on")
    port = re.search(r":(\d+) \(TLS\)", banner).group(1)

    def client(name: str) -> Proc:
        c = Proc([PY, "-m", "rawiya.client", "--port", port, "--ca", str(pki / "lab-ca.crt"), "--name", name], env)
        c.wait_for(r"connected as")
        return c

    n1 = client("nadia_k7")
    n2 = client("tariq_q2")
    n1.wait_for(r"tariq_q2 joined")
    n3 = client("selma_x9")
    n2.wait_for(r"selma_x9 joined")
    n1.type("مرحبا بالجميع، هذه رسالة اختبار عربية")
    for c in (n1, n2, n3):
        c.wait_for("مرحبا بالجميع")
    n2.type("/users")
    n2.wait_for(r"online \(3\)")
    n3.type("hello from selma \x1b[31mred\x1b[0m")  # refused locally: control characters
    n3.wait_for(r"not sent")
    n3.type("/whoami")
    n3.wait_for(r"unknown command")
    n3.type("//slash is sent as text")
    n1.wait_for(r"/slash is sent as text")
    n2.type("/help")
    n2.wait_for(r"/quit")
    n3.type("/quit")
    n1.wait_for(r"selma_x9 left")
    n2.p.stdin.close()  # EOF also ends a session
    n1.wait_for(r"tariq_q2 left")
    n1.type("/quit")
    for c in (n1, n2, n3):
        c.p.wait(10)
    time.sleep(0.2)
    server.p.send_signal(2)
    server.p.wait(10)
    time.sleep(0.2)

    blocks = [f"# rawiya 1.0.0: 3-client journey over TLS (synthetic, recorded by scripts/record_journey.py)",
              f"# server: python -m rawiya.server --port auto --cert <lab>/server.crt --key <lab>/server.key",
              f"# server exit code: {server.p.returncode}", ""]
    blocks += ["== server stdout =="] + server.out + [""]
    blocks += ["== server stderr (JSON event log; no message text) =="] + server.err + [""]
    for name, c in (("nadia_k7", n1), ("tariq_q2", n2), ("selma_x9", n3)):
        blocks += [f"== client {name} (exit {c.p.returncode}) =="] + c.out
        if c.err:
            blocks += [f"-- stderr --"] + c.err
        blocks.append("")
    text = "\n".join(blocks).replace(port, "<port>").replace(str(tmp), "<tmp>")
    args.out.write_text(text, encoding="utf-8")
    print(text)
    ok = server.p.returncode == 0 and all(c.p.returncode == 0 for c in (n1, n2, n3))
    leaked = "مرحبا" in "\n".join(server.err)
    return 0 if ok and not leaked else 1


if __name__ == "__main__":
    sys.exit(main())
