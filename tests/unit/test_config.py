from __future__ import annotations

import os

import pytest

from rawiya import protocol as p
from rawiya.config import AUTO_PORT, ClientConfig, ConfigError, ServerConfig, is_loopback_host, parse_port


@pytest.mark.parametrize("value,expected", [("1024", 1024), ("65535", 65535), ("auto", AUTO_PORT), (" AUTO ", AUTO_PORT),
                                            (40123, 40123)])
def test_ports_ok(value, expected):
    assert parse_port(value, allow_auto=True) == expected


@pytest.mark.parametrize("value", ["1023", "80", "65536", "0", "-1", "abc", "", "8e3", 70000])
def test_ports_refused(value):
    with pytest.raises(ConfigError):
        parse_port(value, allow_auto=True)


def test_auto_port_only_for_server():
    with pytest.raises(ConfigError):
        parse_port("auto", allow_auto=False)


def test_server_tls_ok(certs):
    cfg = ServerConfig.build("127.0.0.1", "auto", str(certs / "server.crt"), str(certs / "server.key"))
    assert cfg.cert and cfg.key and not cfg.insecure_local


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "example.org", ""])
def test_wildcard_and_names_refused(certs, host):
    with pytest.raises(ConfigError):
        ServerConfig.build(host, "auto", str(certs / "server.crt"), str(certs / "server.key"), allow_lan=True)


def test_lan_needs_flag_and_private_address(certs):
    c, k = str(certs / "server.crt"), str(certs / "server.key")
    with pytest.raises(ConfigError, match="allow-lan"):
        ServerConfig.build("192.168.56.10", "auto", c, k)
    assert ServerConfig.build("192.168.56.10", "auto", c, k, allow_lan=True).host == "192.168.56.10"
    with pytest.raises(ConfigError, match="public"):
        ServerConfig.build("8.8.8.8", "auto", c, k, allow_lan=True)


def test_tls_files_required(certs, tmp_path):
    with pytest.raises(ConfigError, match="--cert"):
        ServerConfig.build("127.0.0.1", "auto", None, None)
    with pytest.raises(ConfigError, match="not found"):
        ServerConfig.build("127.0.0.1", "auto", str(tmp_path / "none.crt"), str(certs / "server.key"))


def test_world_readable_key_refused(certs, tmp_path):
    key = tmp_path / "loose.key"
    key.write_bytes((certs / "server.key").read_bytes())
    os.chmod(key, 0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        ServerConfig.build("127.0.0.1", "auto", str(certs / "server.crt"), str(key))


def test_insecure_local_rules(certs):
    assert ServerConfig.build("127.0.0.1", "auto", None, None, insecure_local=True).insecure_local
    with pytest.raises(ConfigError, match="loopback"):
        ServerConfig.build("192.168.56.10", "auto", None, None, insecure_local=True, allow_lan=True)
    with pytest.raises(ConfigError):
        ServerConfig.build("127.0.0.1", "auto", str(certs / "server.crt"), str(certs / "server.key"), insecure_local=True)


@pytest.mark.parametrize(
    "field,value",
    [("output_queue", 65), ("output_queue", 0), ("max_frame", 9000), ("chat_rate_per_s", 0), ("max_connections", 0), ("max_connections", 51),
     ("write_timeout", 0), ("dedup_window", 0), ("pong_timeout", -1)],
)
def test_bad_limits(field, value):
    with pytest.raises(ConfigError):
        ServerConfig.build("127.0.0.1", "auto", None, None, insecure_local=True, limits=p.Limits(**{field: value}))


def test_bad_log_level():
    with pytest.raises(ConfigError):
        ServerConfig.build("127.0.0.1", "auto", None, None, insecure_local=True, log_level="chatty")


def test_client_config(certs):
    cfg = ClientConfig.build("localhost", "40123", str(certs / "lab-ca.crt"), "nadia_k7")
    assert cfg.port == 40123 and cfg.ca is not None
    with pytest.raises(ConfigError, match="--ca"):
        ClientConfig.build("localhost", "40123", None, "nadia_k7")
    with pytest.raises(ConfigError, match="reserved"):
        ClientConfig.build("localhost", "40123", str(certs / "lab-ca.crt"), "Admin")
    with pytest.raises(ConfigError, match="name"):
        ClientConfig.build("localhost", "40123", str(certs / "lab-ca.crt"), "x")
    with pytest.raises(ConfigError):
        ClientConfig.build("10.0.0.5", "40123", None, "nadia_k7", insecure_local=True)
    with pytest.raises(ConfigError):
        ClientConfig.build("", "40123", str(certs / "lab-ca.crt"), "nadia_k7")
    assert ClientConfig.build("127.0.0.1", "40123", None, "nadia_k7", insecure_local=True).insecure_local


def test_loopback_detection():
    assert is_loopback_host("localhost") and is_loopback_host("127.0.0.9") and is_loopback_host("::1")
    assert not is_loopback_host("10.0.0.1") and not is_loopback_host("lab.example")
