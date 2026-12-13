#!/usr/bin/env python3
"""TC-13 / NFR-01..03 load run: 50 TLS clients, 20 msg/s in total, delivery latency and server resources.

    python scripts/load_test.py --out docs/perf/load-results.json

The server runs as its own process, pinned to 2 CPUs with taskset when available and capped at
2 GB of address space (SRS target: 2 vCPU / 2 GB RAM). The load generator runs here, pinned to the other CPUs. Latency is measured from the
moment a CHAT is written to the moment each of the 50 clients reads the MESSAGE, on one clock.
After the run every client quits; then 100 connect/disconnect cycles check for leaked sockets.
Exit code 0 only when every target is met (otherwise the JSON says which one FAILED).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import resource
import secrets
import shutil
import ssl
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rawiya import protocol as p  # noqa: E402
from rawiya.client import make_client_tls_context  # noqa: E402


def proc_status(pid: int) -> dict[str, int]:
    out = {}
    with open(f"/proc/{pid}/status", encoding="ascii") as fh:
        for line in fh:
            if line.startswith(("VmRSS:", "VmHWM:", "Threads:")):
                k, v = line.split(":", 1)
                out[k] = int(v.split()[0])
    out["fds"] = len(os.listdir(f"/proc/{pid}/fd"))
    return out


def pct(values: list[float], q: float) -> float:
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(q / 100 * (len(s) - 1)))))
    return s[k]


class LoadClient:
    def __init__(self, name: str, reader, writer, stats: dict) -> None:
        self.name, self.reader, self.writer, self.stats = name, reader, writer, stats
        self.received = 0
        self.task: asyncio.Task | None = None

    async def send(self, obj: dict) -> None:
        self.writer.write(p.encode_frame(obj))
        await self.writer.drain()

    async def recv_loop(self) -> None:
        try:
            while True:
                payload = await p.read_frame(self.reader, 10)
                if payload is None:
                    return
                now = time.perf_counter()
                obj = json.loads(payload)
                t = obj["type"]
                if t == "MESSAGE":
                    sent = self.stats["sent_at"].get(obj["client_msg_id"])
                    if sent is not None:
                        self.stats["latency"].append(now - sent)
                    self.received += 1
                elif t == "ACK":
                    sent = self.stats["sent_at"].get(obj["client_msg_id"])
                    if sent is not None:
                        self.stats["ack_latency"].append(now - sent)
                elif t == "PING":
                    await self.send(p.msg("PONG", nonce=obj["nonce"]))
                elif t == "ERROR":
                    self.stats["errors"].append(obj["code"])
        except (ConnectionError, OSError, ssl.SSLError, p.ProtocolError):
            self.stats["errors"].append("connection_lost")


async def connect(port: int, ctx: ssl.SSLContext, name: str, stats: dict) -> LoadClient:
    r, w = await asyncio.open_connection("localhost", port, ssl=ctx, server_hostname="localhost")
    w.write(p.encode_frame(p.msg("HELLO", nickname=name)))
    await w.drain()
    while True:
        obj = json.loads(await p.read_frame(r, 10))
        if obj["type"] == "WELCOME":
            break
        if obj["type"] == "ERROR":
            raise RuntimeError(f"HELLO refused: {obj}")
    c = LoadClient(name, r, w, stats)
    c.task = asyncio.create_task(c.recv_loop())
    return c


async def run_load(args, port: int, ctx: ssl.SSLContext, server_pid: int) -> dict:
    stats: dict = {"sent_at": {}, "latency": [], "ack_latency": [], "errors": []}
    samples: list[dict] = []
    base = proc_status(server_pid)
    t0 = time.perf_counter()
    clients = []
    for i in range(args.clients):
        clients.append(await connect(port, ctx, f"ld{secrets.token_hex(4)}_{i:02d}", stats))
    connect_s = time.perf_counter() - t0
    await asyncio.sleep(1.0)
    samples.append(proc_status(server_pid))

    interval = 1.0 / args.rate
    total = int(args.rate * args.duration)
    start = time.perf_counter()
    next_sample = start
    for n in range(total):
        target = start + n * interval
        delay = target - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        c = clients[n % len(clients)]
        mid = str(uuid.uuid4())
        stats["sent_at"][mid] = time.perf_counter()
        await c.send(p.msg("CHAT", client_msg_id=mid, text=f"حمل {n} " + "x" * 40))
        if time.perf_counter() >= next_sample:
            samples.append(proc_status(server_pid))
            next_sample += 0.5
    send_s = time.perf_counter() - start
    deadline = time.perf_counter() + 10
    expected = total * len(clients)
    while len(stats["latency"]) < expected and time.perf_counter() < deadline:
        await asyncio.sleep(0.1)
    peak = proc_status(server_pid)
    samples.append(peak)

    for c in clients:
        await c.send(p.msg("QUIT"))
    await asyncio.gather(*(c.task for c in clients), return_exceptions=True)
    for c in clients:
        c.writer.close()
    await asyncio.sleep(1.5)
    after = proc_status(server_pid)

    lat_ms = [x * 1000 for x in stats["latency"]]
    ack_ms = [x * 1000 for x in stats["ack_latency"]]
    return {
        "clients": args.clients,
        "rate_msgs_per_s": args.rate,
        "duration_s": args.duration,
        "messages_sent": total,
        "actual_send_seconds": round(send_s, 2),
        "actual_rate_msgs_per_s": round(total / send_s, 2),
        "deliveries_expected": expected,
        "deliveries_received": len(lat_ms),
        "errors": sorted(set(stats["errors"])),
        "connect_all_seconds": round(connect_s, 3),
        "latency_ms": {
            "p50": round(pct(lat_ms, 50), 2), "p95": round(pct(lat_ms, 95), 2), "p99": round(pct(lat_ms, 99), 2),
            "max": round(max(lat_ms), 2), "mean": round(statistics.fmean(lat_ms), 2),
        },
        "ack_latency_ms": {"p50": round(pct(ack_ms, 50), 2), "p95": round(pct(ack_ms, 95), 2)},
        "server": {
            "rss_kb_idle_before": base["VmRSS"],
            "rss_kb_peak_sampled": max(s["VmRSS"] for s in samples),
            "vm_hwm_kb": peak["VmHWM"],
            "fds_before": base["fds"],
            "fds_with_clients": max(s["fds"] for s in samples),
            "fds_after_quit": after["fds"],
            "threads": peak["Threads"],
        },
    }


async def run_reconnects(port: int, ctx: ssl.SSLContext, server_pid: int, cycles: int) -> dict:
    stats: dict = {"sent_at": {}, "latency": [], "ack_latency": [], "errors": []}
    before = proc_status(server_pid)
    for i in range(cycles):
        c = await connect(port, ctx, f"rc{secrets.token_hex(3)}_{i:03d}", stats)
        if i % 2:
            await c.send(p.msg("QUIT"))
            await asyncio.wait_for(c.task, 5)
            c.writer.close()
        else:
            c.writer.transport.abort()  # abrupt drop
            c.task.cancel()
    await asyncio.sleep(1.5)
    after = proc_status(server_pid)
    return {"cycles": cycles, "fds_before": before["fds"], "fds_after": after["fds"],
            "rss_kb_before": before["VmRSS"], "rss_kb_after": after["VmRSS"], "threads_after": after["Threads"]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clients", type=int, default=50)
    ap.add_argument("--rate", type=float, default=20.0, help="messages per second, all clients together")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--server-cpus", default="0,1")
    ap.add_argument("--load-cpus", default="2,3")
    ap.add_argument("--reconnects", type=int, default=100)
    ap.add_argument("--mem-limit-mb", type=int, default=2048,
                    help="address-space cap for the server process (SRS host has 2 GB RAM); 0 = none")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "perf" / "load-results.json")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="rawiya-load-"))
    pki = tmp / "pki"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "make_lab_certs.py"), "--out", str(pki)], check=True,
                   stdout=subprocess.DEVNULL)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    cmd = [sys.executable, "-m", "rawiya.server", "--port", "auto", "--cert", str(pki / "server.crt"),
           "--key", str(pki / "server.key"), "--log-level", "warning"]
    taskset = shutil.which("taskset")
    if taskset and args.server_cpus:
        cmd = [taskset, "-c", args.server_cpus] + cmd
        try:
            os.sched_setaffinity(0, {int(c) for c in args.load_cpus.split(",")})
        except (OSError, ValueError):
            pass
    log_path = tmp / "server.log"
    with open(log_path, "w", encoding="utf-8") as log_fh:
        def cap_memory() -> None:  # runs in the child before exec; RLIMIT_AS is stricter than a 2 GB RAM box
            if args.mem_limit_mb:
                lim = args.mem_limit_mb * 1024 * 1024
                resource.setrlimit(resource.RLIMIT_AS, (lim, lim))

        server = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log_fh, env=env, text=True,
                                  preexec_fn=cap_memory)
        line = server.stdout.readline()
        m = re.search(r":(\d+) \(TLS\)", line)
        if not m:
            server.kill()
            print("server did not start:", line, file=sys.stderr)
            return 2
        port = int(m.group(1))
        ctx = make_client_tls_context(str(pki / "lab-ca.crt"))
        try:
            load = asyncio.run(run_load(args, port, ctx, server.pid))
            reconnect = asyncio.run(run_reconnects(port, ctx, server.pid, args.reconnects))
            affinity = open(f"/proc/{server.pid}/status").read().split("Cpus_allowed_list:")[1].split()[0]
            as_limit = open(f"/proc/{server.pid}/limits").read().split("Max address space")[1].split()[0]
        finally:
            server.send_signal(2)
            try:
                server.wait(15)
            except subprocess.TimeoutExpired:
                server.kill()
    lat = load["latency_ms"]
    checks = {
        "NFR-01 p95 delivery <= 250 ms": lat["p95"] <= 250,
        "NFR-01 all deliveries received, no errors": load["deliveries_received"] == load["deliveries_expected"]
        and not load["errors"],
        "NFR-01 achieved rate >= 19.5 msg/s": load["actual_rate_msgs_per_s"] >= 19.5,
        "NFR-02 peak RSS <= 256 MB": load["server"]["vm_hwm_kb"] <= 256 * 1024,
        "NFR-03 no leaked fds after 100 reconnects": reconnect["fds_after"] <= reconnect["fds_before"],
        "NFR-03 fds back to baseline after quit": load["server"]["fds_after_quit"] <= load["server"]["fds_before"],
        "server exit code 0 on SIGINT": server.returncode == 0,
    }
    result = {
        "when_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {"python": platform.python_version(), "kernel": platform.release(), "cpus_total": os.cpu_count(),
                 "server_cpus_allowed": affinity,
                 "server_max_address_space_bytes": as_limit, "mem_total_kb": int(open("/proc/meminfo").readline().split()[1])},
        "load": load,
        "reconnects": reconnect,
        "server_exit_code": server.returncode,
        "server_log_lines": sum(1 for _ in open(log_path, encoding="utf-8")),
        "checks": {k: ("PASS" if v else "FAIL") for k, v in checks.items()},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result["checks"], indent=2))
    print(f"latency ms: {lat}; server peak RSS {load['server']['vm_hwm_kb']} kB; written to {args.out}")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
