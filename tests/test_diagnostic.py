import json
import stat
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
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


def test_interrupted_owner_wakes_retry_and_releases_id(tmp_path, monkeypatch):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    from backend.research_engine import engine

    task = Diagnostic(str(uuid.uuid4()), "a" * 64, "extension", b"input")
    service = engine.Engine(task.dataset, tmp_path, False, None, 4096)
    session = MagicMock(features=("extension",))
    service.provider = MagicMock(active=session, features=session.features)
    entered, joined = threading.Event(), threading.Event()

    def fail(*args):
        entered.set()
        assert joined.wait(3)
        raise RuntimeError("interrupted")

    def remaining():
        joined.set()
        return 3

    monkeypatch.setattr(engine.ledger, "lookup", lambda request: None)
    commit = MagicMock(return_value=(1, 2, 3))
    monkeypatch.setattr(engine.ledger, "commit", commit)
    service.pool.compute = MagicMock(side_effect=fail)
    with ThreadPoolExecutor(2) as threads:
        original = threads.submit(service.submit, task, session)
        assert entered.wait(3)
        with pytest.raises(ValueError, match="another request"):
            service.submit(replace(task, input_ref=b"changed"), session)
        other = threads.submit(service.submit, task, session, time_left=remaining)
        for call in (original, other):
            with pytest.raises(RuntimeError, match="interrupted"):
                call.result(timeout=4)
    service.pool.compute.assert_called_once()
    commit.assert_not_called()
    service.pool.compute = MagicMock(return_value=(1, 2, 3))
    assert service.submit(task, session) == (1, 2, 3)
    commit.assert_called_once_with(task, (1, 2, 3))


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
