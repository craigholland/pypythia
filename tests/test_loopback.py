"""Exercise TLS selection on both sides of an interrupted Windows file replacement."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from backend.adapters import lifecycle, loopback
from backend.adapters.database import credentials, protect
from backend.adapters.paths import Storage, credential

PIN = "tls.pem"
KEY = "tls.key"


@pytest.fixture
def deadline(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path / "control"))
    Storage.new(None, None).initialize(protect)
    credentials()
    lifecycle.write("settings.json", {"phase": "active", "database": "research_v2"})
    return selected().not_valid_after_utc - timedelta(days=2)


def selected():
    cert = x509.load_pem_x509_certificate(credential(PIN).read_bytes())
    cert.verify_directly_issued_by(cert)
    key = load_pem_private_key(credential(KEY).read_bytes(), None)
    assert key.public_key() == cert.public_key()
    return cert


def test_exact_boundary_and_repeated_renewals(deadline):
    original = selected()
    assert loopback.prepare(deadline - timedelta(microseconds=1)) == deadline
    assert selected() == original
    for _ in range(3):
        when = deadline
        deadline = loopback.prepare(when)
        updated = selected()
        assert updated.public_key() != original.public_key()
        assert updated.not_valid_after_utc == when + timedelta(days=14)
        assert deadline == when + timedelta(days=12)
        assert loopback.prepare(when) == deadline
        assert selected() == updated
        original = updated


# Kill a real supervisor after staging, immediately before or after publication.
INTERRUPT = """
import os, sys
from datetime import datetime
from backend.adapters import lifecycle, loopback
from backend.adapters.native import take_lock

def interrupt(source, destination):
    assert take_lock("supervisor") is None and take_lock("backend") is None
    if sys.argv[1] == "after":
        source.replace(destination)
    os._exit(67)

loopback._replace = interrupt
lifecycle.utc_now = lambda: datetime.fromisoformat(sys.argv[2])
lifecycle.supervise(True)
"""


@pytest.mark.parametrize("point", ["before", "after"])
def test_real_interruption_and_retry(deadline, point):
    original = selected()
    result = subprocess.run(
        [sys.executable, "-B", "-c", INTERRUPT, point, deadline.isoformat()], timeout=15
    )
    assert result.returncode == 67
    assert lifecycle.state()["state"] == "starting"
    published = x509.load_pem_x509_certificate(credential(PIN).read_bytes())
    assert (published == original) == (point == "before")
    stage = credential("tls.next.key")
    assert stage.exists()
    lifecycle.control("reset")
    lifecycle.control("open")
    assert lifecycle.state()["state"] == "stopped"
    assert stage.exists()
    with lifecycle.take_lock("supervisor"), lifecycle.take_lock("backend"):
        loopback.prepare(deadline)
    retried = selected()
    assert retried != original
    if point == "after":
        assert retried == published
    assert not stage.exists() and not credential("tls.next.pem").exists()


def test_invalid_candidate_cannot_replace_pin(deadline, monkeypatch):
    original = selected()
    wrong_key, _ = loopback.tls_identity(deadline)
    _, another = loopback.tls_identity(deadline)
    with monkeypatch.context() as patch:
        patch.setattr(loopback, "tls_identity", lambda now: (wrong_key, another))
        with pytest.raises(ValueError, match="replacement"):
            loopback.prepare(deadline)
    assert selected() == original
    loopback.prepare(deadline)
    assert selected() != original


def test_unrecoverable_mismatch_fails_closed(deadline):
    original = selected()
    credential(KEY).write_bytes(loopback.tls_identity()[0])
    with pytest.raises(ValueError, match="matching"):
        loopback.prepare(deadline)
    assert x509.load_pem_x509_certificate(credential(PIN).read_bytes()) == original


def test_clock_rollback_does_not_replace_the_pin(deadline):
    original = selected()
    with pytest.raises(ValueError, match="not yet valid"):
        loopback.prepare(datetime.now(UTC) - timedelta(days=1))
    assert selected() == original


def test_activation_retries_transient_sharing_violation(deadline, monkeypatch):
    cls = type(credential(PIN))
    replace = cls.replace
    denied = []

    def contend(path, destination):
        if destination == credential(PIN) and not denied:
            denied.append(True)
            raise PermissionError
        return replace(path, destination)

    monkeypatch.setattr(cls, "replace", contend)
    loopback.prepare(deadline)
    assert denied and selected().not_valid_after_utc == deadline + timedelta(days=14)
