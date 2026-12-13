#!/usr/bin/env python3
"""Create a private lab CA and a server certificate for rawiya (uses the openssl CLI).

    python scripts/make_lab_certs.py --out ~/.rawiya-lab

Writes into --out (created with mode 700; must be empty or absent):
    lab-ca.crt     CA certificate: give this to clients (--ca)
    lab-ca.key     CA private key (mode 600): keep it offline, never commit it
    server.crt     server certificate (SAN: localhost, 127.0.0.1, ::1 by default)
    server.key     server private key (mode 600)

The CA and server subject names carry a random suffix, so no two labs share a guessable
name. Keys are EC P-256. Nothing is written inside the repository unless you ask for it,
and .gitignore excludes *.key and *.crt anyway.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run(args: list[str]) -> None:
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"error: openssl failed ({args[1]}): {proc.stderr.strip()[:300]}")


def san_entry(value: str) -> str:
    try:
        ipaddress.ip_address(value)
        return f"IP:{value}"
    except ValueError:
        if not value or any(c in value for c in ",=\n\r \t"):
            raise SystemExit(f"error: bad SAN name {value!r}")
        return f"DNS:{value}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="directory to create (must be empty or absent)")
    ap.add_argument("--san", action="append", default=None,
                    help="subject alternative name for the server (repeatable); default localhost, 127.0.0.1, ::1")
    ap.add_argument("--days", type=int, default=90, help="validity in days (1-825, default 90)")
    args = ap.parse_args(argv)

    openssl = shutil.which("openssl")
    if openssl is None:
        print("error: the openssl command is required", file=sys.stderr)
        return 2
    if not 1 <= args.days <= 825:
        print("error: --days must be 1..825", file=sys.stderr)
        return 2
    out = Path(args.out).expanduser()
    if out.exists() and any(out.iterdir()):
        print(f"error: {out} is not empty; refusing to overwrite keys", file=sys.stderr)
        return 2
    os.umask(0o077)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out, 0o700)

    sans = args.san or ["localhost", "127.0.0.1", "::1"]
    san_line = ",".join(san_entry(s) for s in sans)
    tag = secrets.token_hex(5)
    ca_key, ca_crt = out / "lab-ca.key", out / "lab-ca.crt"
    srv_key, srv_crt = out / "server.key", out / "server.crt"
    days = str(args.days)

    run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
         "-keyout", str(ca_key), "-out", str(ca_crt), "-days", days, "-sha256",
         "-subj", f"/O=LAB NOTEBOOK/CN=rawiya lab CA {tag}",
         "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign"])
    with tempfile.TemporaryDirectory() as tmp:
        csr = Path(tmp) / "server.csr"
        ext = Path(tmp) / "server.ext"
        run([openssl, "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", str(srv_key), "-out", str(csr), "-subj", f"/O=LAB NOTEBOOK/CN=rawiya server {tag}"])
        ext.write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName={san_line}\n",
            encoding="ascii",
        )
        serial = "0x" + secrets.token_hex(16)
        run([openssl, "x509", "-req", "-in", str(csr), "-CA", str(ca_crt), "-CAkey", str(ca_key),
             "-set_serial", serial, "-days", days, "-sha256", "-extfile", str(ext), "-out", str(srv_crt)])
    for key in (ca_key, srv_key):
        os.chmod(key, 0o600)
    for crt in (ca_crt, srv_crt):
        os.chmod(crt, 0o644)
    print(f"lab CA      : {ca_crt}  (CN 'rawiya lab CA {tag}')")
    print(f"server cert : {srv_crt}  (SAN {san_line})")
    print(f"server key  : {srv_key}  (mode 600)")
    print(f"CA key      : {ca_key}  (mode 600; keep offline)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
