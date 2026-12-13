# Lab certificates and the optional Wireshark lesson

## Why a private CA

The client trusts exactly one certificate authority: the lab CA you give it with `--ca`. The system
trust store is not loaded, so a certificate from any other CA, public ones included, is refused. The
client also checks that the server certificate names the host it connected to (`localhost` by default),
and refuses TLS older than 1.2.

## Create them

```bash
python scripts/make_lab_certs.py --out ~/.rawiya-lab
python scripts/make_lab_certs.py --out ~/.rawiya-lab-lan --san localhost --san 192.168.56.10 --days 30
```

| Option | Meaning |
|---|---|
| `--out DIR` | required; created with mode 700; must not exist or be empty (nothing is overwritten) |
| `--san NAME` | a DNS name or IP address for the server certificate; repeat it; default `localhost`, `127.0.0.1`, `::1` |
| `--days N` | lifetime, 1–825 days, default 90 |

Files written:

| File | Mode | Who gets it |
|---|---|---|
| `lab-ca.crt` | 644 | every client (`--ca`) |
| `lab-ca.key` | 600 | nobody; keep it offline, or delete it once the server certificate exists |
| `server.crt` | 644 | the server (`--cert`) |
| `server.key` | 600 | the server only (`--key`) |

Details: EC P-256 keys; the CA is `CA:TRUE, pathlen:0` with `keyCertSign, cRLSign`; the server
certificate is `CA:FALSE` with `serverAuth` and the SAN list; serial numbers are random. Both subject
names end in a random 10-hex suffix (for example `rawiya lab CA 4f0c2a9e71`), so two labs never share a
guessable identity. The script calls `openssl` with argument lists (no shell) under `umask 077`.

The server refuses to start if `server.key` is readable by group or others
(`error: … run chmod 600 …`, exit 2). `.gitignore` excludes `*.key`, `*.crt` and `*.pem`.

Check a certificate:

```bash
openssl x509 -in ~/.rawiya-lab/server.crt -noout -subject -ext subjectAltName -enddate
```

## Optional: compare plaintext and TLS in Wireshark

Only on your own machine, on the loopback interface, capturing only your own lab traffic.

1. Plaintext (lesson mode, loopback only; both sides print a warning):
   ```bash
   rawiya-server --port 47311 --insecure-local
   rawiya-client --port 47311 --insecure-local --name nadia_k7
   ```
   Capture on `lo` with the filter `tcp.port == 47311`. Each frame's 4-byte length and its JSON,
   including the chat text, are readable.
2. TLS: start the server with `--cert/--key` and the client with `--ca` on another port. The same
   capture shows a TLS handshake and then only encrypted application data.

This lesson was **not executed** for the release: neither Wireshark nor tcpdump is installed on the
build host, and the SRS marks it optional. The plaintext and TLS behaviour themselves are covered by
tests (`test_plaintext_lesson_mode_on_loopback`, `test_plaintext_client_gets_nothing_from_tls_server`,
`test_insecure_local_mode_warns_on_both_sides`).
