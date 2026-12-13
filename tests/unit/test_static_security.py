"""NFR-07: no eval/exec/pickle/shell in the application code; loopback by default; no predictable defaults."""

from __future__ import annotations

import ast
from pathlib import Path

from rawiya import protocol as p
from rawiya.client import build_parser as client_parser
from rawiya.server import build_parser as server_parser

# Scan the package that is actually imported (the source tree, or the installed copy in a release check).
SRC = Path(p.__file__).resolve().parent
EXPECTED_MODULES = {"__init__", "__main__", "protocol", "config", "logging", "room", "session", "server", "client"}
BANNED_BUILTINS = {"eval", "exec", "compile", "__import__"}
BANNED_ATTRS = {"system", "popen", "spawnl", "spawnv", "execv", "execve", "loads_pickle"}
BANNED_MODULES = {"pickle", "marshal", "shelve", "subprocess", "ctypes"}


def test_no_dangerous_calls_or_modules():
    found = {path.stem for path in SRC.glob("*.py")}
    assert EXPECTED_MODULES <= found, f"scan would miss modules: {EXPECTED_MODULES - found}"
    for path in SRC.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & BANNED_MODULES, path
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in BANNED_MODULES, path
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    assert node.func.id not in BANNED_BUILTINS, f"{path}: {node.func.id}"
                elif isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in BANNED_ATTRS, f"{path}: {node.func.attr}"
                for kw in node.keywords:
                    assert not (kw.arg == "shell"), path


def test_defaults_are_loopback_and_have_no_fixed_port():
    s = server_parser()
    assert s.get_default("host") == "127.0.0.1"
    port_action = next(a for a in s._actions if a.dest == "port")
    assert port_action.required and port_action.default is None  # no well-known default port
    c = client_parser()
    assert next(a for a in c._actions if a.dest == "port").required
    assert next(a for a in c._actions if a.dest == "name").required  # no default user name
    assert "8765" not in "".join(path.read_text() for path in SRC.glob("*.py"))


def test_reserved_names_cover_the_obvious_impersonations():
    for nick in ("server", "admin", "root", "system", "moderator", "operator", "everyone", "guest"):
        assert p.is_reserved_nickname(nick.upper())
