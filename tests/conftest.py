from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:  # allow running from a source checkout without installing
    sys.path.insert(0, str(ROOT / "src"))

from tests.helpers import make_certs  # noqa: E402


@pytest.fixture(scope="session")
def certs(tmp_path_factory) -> Path:
    """Trusted lab CA + localhost server certificate."""
    return make_certs(tmp_path_factory.mktemp("lab") / "pki")


@pytest.fixture(scope="session")
def foreign_certs(tmp_path_factory) -> Path:
    """A second, unrelated lab CA (clients do not trust it)."""
    return make_certs(tmp_path_factory.mktemp("foreign") / "pki")


@pytest.fixture(scope="session")
def wrong_host_certs(tmp_path_factory) -> Path:
    """Certificate for a different host name only (SAN mismatch for localhost)."""
    return make_certs(tmp_path_factory.mktemp("wronghost") / "pki", "rawiya-elsewhere.invalid")
