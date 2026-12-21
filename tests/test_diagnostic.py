import json
import stat
import uuid
from unittest.mock import MagicMock

import pytest

from backend.domain.diagnostic import Diagnostic
from backend.market_data import fixture as market


def test_idempotency():
    version = "a" * 64
    d = Diagnostic(str(uuid.uuid4()), version, "cpu")
    d.validate()
    assert d.retry((version, "cpu", b"", 2, 3, 4)) == (2, 3, 4)
    with pytest.raises(ValueError, match="another request"):
        d.retry((version, "gpu", b"", 2, 3, 4))
    with pytest.raises(ValueError, match="version mismatch"):
        d.require_active("b" * 64)
    with pytest.raises(ValueError, match="dataset version"):
        Diagnostic(d.key, "invalid", d.executor).validate()


def test_committed_receipt_skips_dispatch_and_inactive_check(tmp_path, monkeypatch):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    from backend.adapters import ledger

    db = MagicMock()
    monkeypatch.setattr(ledger, "connection", lambda: db)
    row = db.__enter__.return_value.execute.return_value.fetchone
    request = Diagnostic(str(uuid.uuid4()), "a" * 64, "cpu")
    row.return_value = (request.dataset, "cpu", b"", 2, 3, 4)
    compute = MagicMock(side_effect=AssertionError("Unexpected dispatch"))
    assert ledger.submit(request, "b" * 64, compute) == (2, 3, 4)
    row.return_value = None
    with pytest.raises(ValueError, match="version mismatch"):
        ledger.submit(request, "b" * 64, compute)
    compute.assert_not_called()


def test_file_identity(tmp_path):
    for name in ("Staging", "Published", "Manifests"):
        (tmp_path / name).mkdir()
    version = market.publish(tmp_path)
    target = market.resolve(tmp_path, version)
    manifest = tmp_path / "Manifests" / f"{version}.json"
    assert len(market.load(target, version)) == 65536
    assert json.loads(manifest.read_text()) == {
        "version": version,
        "path": f"Published/{version}/sample.parquet",
        "sha256": version,
    }
    assert not target.stat().st_mode & stat.S_IWRITE
    with pytest.raises(FileExistsError):
        market.publish(tmp_path)
    assert not list((tmp_path / "Staging").iterdir())
    with pytest.raises(ValueError, match="integrity"):
        market.load(target, "0" * 64)
    with pytest.raises(ValueError, match="version"):
        market.resolve(tmp_path, "../escape")
    manifest.chmod(stat.S_IWRITE)
    manifest.write_text(json.dumps(market.manifest(version) | {"path": "../elsewhere"}))
    with pytest.raises(ValueError, match="manifest"):
        market.resolve(tmp_path, version)
