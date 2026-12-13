"""Validated server and client configuration.

There is no default port: the operator names one (1024-65535) or asks for ``auto``,
which lets the OS pick a free random port that is printed at start-up.
"""

from __future__ import annotations

import ipaddress
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .protocol import Limits, is_reserved_nickname, is_valid_nickname

PORT_MIN = 1024
PORT_MAX = 65535
AUTO_PORT = 0  # internal marker for "--port auto"


class ConfigError(ValueError):
    """Invalid configuration, reported to the user without a traceback."""


def parse_port(value: str | int, allow_auto: bool) -> int:
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "auto":
            if not allow_auto:
                raise ConfigError("port 'auto' is only valid for the server")
            return AUTO_PORT
        if not v.isdigit():
            raise ConfigError(f"port must be a number {PORT_MIN}-{PORT_MAX} or 'auto'")
        value = int(v)
    if not PORT_MIN <= value <= PORT_MAX:
        raise ConfigError(f"port must be between {PORT_MIN} and {PORT_MAX}")
    return value


def is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_bind_host(host: str, allow_lan: bool) -> str:
    host = host.strip()
    if not host:
        raise ConfigError("host must not be empty")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        if host.lower() == "localhost":
            return host
        raise ConfigError("server host must be an IP address or 'localhost'") from None
    if addr.is_unspecified:
        raise ConfigError("listening on every interface (0.0.0.0 / ::) is refused; give one address")
    if not addr.is_loopback:
        if not allow_lan:
            raise ConfigError("non-loopback address needs --allow-lan (authorised lab LAN only)")
        if not (addr.is_private or addr.is_link_local):
            raise ConfigError("only private LAN addresses are allowed; public addresses are refused")
    return host


def check_readable_file(path: Path, what: str) -> Path:
    if not path.is_file():
        raise ConfigError(f"{what} not found or not a regular file: {path}")
    if not os.access(path, os.R_OK):
        raise ConfigError(f"{what} is not readable: {path}")
    return path


def check_private_key(path: Path) -> Path:
    check_readable_file(path, "private key")
    mode = stat.S_IMODE(path.stat().st_mode)
    if os.name == "posix" and mode & 0o077:
        raise ConfigError(f"private key {path} is readable by group/others (mode {mode:o}); run chmod 600")
    return path


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    cert: Path | None
    key: Path | None
    insecure_local: bool = False
    allow_lan: bool = False
    limits: Limits = field(default_factory=Limits)
    log_level: str = "info"

    @classmethod
    def build(
        cls,
        host: str,
        port: str | int,
        cert: str | None,
        key: str | None,
        insecure_local: bool = False,
        allow_lan: bool = False,
        limits: Limits | None = None,
        log_level: str = "info",
    ) -> "ServerConfig":
        host = validate_bind_host(host, allow_lan)
        port_n = parse_port(port, allow_auto=True)
        limits = limits or Limits()
        validate_limits(limits)
        if log_level not in ("debug", "info", "warning", "error"):
            raise ConfigError("log level must be debug, info, warning or error")
        if insecure_local:
            if not is_loopback_host(host):
                raise ConfigError("--insecure-local works only on a loopback address")
            if cert or key:
                raise ConfigError("--insecure-local cannot be combined with --cert/--key")
            return cls(host, port_n, None, None, True, allow_lan, limits, log_level)
        if not cert or not key:
            raise ConfigError("TLS needs --cert and --key (or --insecure-local on loopback for the lesson)")
        cert_p = check_readable_file(Path(cert), "certificate")
        key_p = check_private_key(Path(key))
        return cls(host, port_n, cert_p, key_p, False, allow_lan, limits, log_level)


def validate_limits(limits: Limits) -> None:
    checks = [
        (1 <= limits.max_connections <= 50, "max_connections must be 1..50 (SRS limit)"),
        (limits.chat_rate_per_s > 0, "chat rate must be positive"),
        (limits.chat_burst >= 1, "chat burst must be >= 1"),
        (1 <= limits.output_queue <= 64, "output queue must be 1..64 frames (SRS NFR-02)"),
        (limits.write_timeout > 0, "write timeout must be positive"),
        (limits.frame_read_timeout > 0, "frame read timeout must be positive"),
        (limits.hello_timeout > 0, "hello timeout must be positive"),
        (limits.idle_before_ping > 0, "idle timeout must be positive"),
        (limits.pong_timeout > 0, "pong timeout must be positive"),
        (limits.close_timeout > 0, "close timeout must be positive"),
        (1 <= limits.dedup_window <= 4096, "dedup window must be 1..4096"),
        (64 <= limits.max_frame <= 8192, "max frame must be 64..8192 bytes"),
        (limits.abuse_threshold >= 1, "abuse threshold must be >= 1"),
        (limits.abuse_window > 0, "abuse window must be positive"),
    ]
    for ok, message in checks:
        if not ok:
            raise ConfigError(message)


@dataclass(frozen=True)
class ClientConfig:
    host: str
    port: int
    ca: Path | None
    name: str
    insecure_local: bool = False
    connect_timeout: float = 10.0
    idle_before_ping: float = 30.0
    pong_timeout: float = 10.0

    @classmethod
    def build(
        cls,
        host: str,
        port: str | int,
        ca: str | None,
        name: str,
        insecure_local: bool = False,
        **timeouts: float,
    ) -> "ClientConfig":
        host = host.strip()
        if not host:
            raise ConfigError("host must not be empty")
        port_n = parse_port(port, allow_auto=False)
        if not is_valid_nickname(name):
            raise ConfigError("name must be 3-24 ASCII letters, digits or _")
        if is_reserved_nickname(name):
            raise ConfigError("that name is reserved; choose another")
        if insecure_local:
            if not is_loopback_host(host):
                raise ConfigError("--insecure-local works only with a loopback host")
            if ca:
                raise ConfigError("--insecure-local cannot be combined with --ca")
            return cls(host, port_n, None, name, True, **timeouts)
        if not ca:
            raise ConfigError("--ca is required: trust the lab CA explicitly")
        return cls(host, port_n, check_readable_file(Path(ca), "CA certificate"), name, False, **timeouts)
