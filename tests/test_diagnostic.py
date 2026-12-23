import json
import stat
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from backend.domain.diagnostic import Diagnostic, Grant, Receipt, Stored
from backend.market_data import fixture as market
from backend.research_engine.engine import Engine


def test_idempotency():
    version = "a" * 64
    d = Diagnostic(str(uuid.uuid4()), version, "cpu")
    d.validate()
    assert d.retry(Stored(d, Receipt(2, 3, 4))) == Receipt(2, 3, 4)
    with pytest.raises(ValueError, match="another request"):
        d.retry(Stored(replace(d, executor="gpu"), Receipt(2, 3, 4)))
    with pytest.raises(ValueError, match="version mismatch"):
        d.require_active("b" * 64)
    with pytest.raises(ValueError, match="dataset version"):
        Diagnostic(d.key, "invalid", d.executor).validate()


def test_committed_receipt_skips_dispatch_and_inactive_check():
    request = Diagnostic(str(uuid.uuid4()), "a" * 64, "cpu")
    store, workers = MagicMock(), MagicMock()
    service = Engine("b" * 64, store, workers)
    store.lookup.return_value = Stored(request, Receipt(2, 3, 4))
    assert service.submit(request) == service.receipt(request) == Receipt(2, 3, 4)
    store.lookup.return_value = None
    assert service.receipt(request) is None
    with pytest.raises(ValueError, match="version mismatch"):
        service.submit(request)
    workers.compute.assert_not_called()
    store.commit.assert_not_called()


def test_interrupted_owner_wakes_retry_and_releases_id():
    task = Diagnostic(str(uuid.uuid4()), "a" * 64, "extension", b"input")
    session = Grant(("extension",), "lab")
    store, workers = MagicMock(), MagicMock(grant=session)
    service = Engine(task.dataset, store, workers)
    entered, joined = threading.Event(), threading.Event()

    def fail(*args):
        entered.set()
        assert joined.wait(3)
        raise RuntimeError("interrupted")

    def remaining():
        joined.set()
        return 3

    store.lookup.return_value = None
    store.commit.side_effect = lambda pair: pair
    workers.compute = MagicMock(side_effect=fail)
    with ThreadPoolExecutor(2) as threads:
        original = threads.submit(service.submit, task, session)
        assert entered.wait(3)
        with pytest.raises(ValueError, match="another request"):
            service.submit(replace(task, input_ref=b"changed"), session)
        other = threads.submit(service.submit, task, session, time_left=remaining)
        for call in (original, other):
            with pytest.raises(RuntimeError, match="interrupted"):
                call.result(timeout=4)
    workers.compute.assert_called_once()
    store.commit.assert_not_called()
    workers.compute = MagicMock(return_value=Receipt(1, 2, 3))
    assert service.submit(task, session) == Receipt(1, 2, 3)
    store.commit.assert_called_once_with(Stored(task, Receipt(1, 2, 3), task.caller(session)))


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
