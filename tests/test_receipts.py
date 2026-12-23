"""Probe storage outcomes and their meaning to independent callers."""

from dataclasses import replace
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest

from backend.adapters import ledger
from backend.domain.capacity import WorkerType
from backend.domain.diagnostic import Diagnostic, Grant, Receipt, Stored
from backend.domain.errors import CommitUncertain, Draining, StorageFailure, UpgradeRequired
from backend.research_engine.engine import Engine


@pytest.fixture
def task():
    return Diagnostic(str(uuid4()), "a" * 64, "cpu")


@pytest.fixture
def db(monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr(ledger, "connection", connection)
    return connection.return_value.__enter__.return_value


@pytest.mark.parametrize("executor", ["cpu", "gpu", "extension", "extension-gpu"])
def test_lookup_only_never_dispatches_or_needs_capacity(task, executor):
    task = replace(task, executor=executor)
    store, workers = MagicMock(), MagicMock()
    service = Engine(task.dataset, store, workers)
    store.lookup.return_value = None
    assert service.receipt(task) is None
    receipt = Receipt(65536, 2**54 + 1, 42)
    store.lookup.return_value = Stored(task, receipt)
    assert service.receipt(task) == receipt
    with pytest.raises(ValueError, match="another request"):
        service.receipt(replace(task, dataset="b" * 64))
    with pytest.raises(PermissionError):
        service.receipt(replace(task, input_ref=b"hidden"))
    store.commit.assert_not_called()
    assert not workers.mock_calls


def test_competing_writer_checked_in_service(task):
    store, workers = MagicMock(), MagicMock()
    service = Engine(task.dataset, store, workers)
    store.lookup.return_value = None
    workers.registry = {"cpu": WorkerType("cpu", "CPU", 256)}
    workers.compute.return_value = Receipt(1, 2, 3)
    store.commit.return_value = Stored(task, Receipt(1, 2, 7))
    assert service.submit(task) == Receipt(1, 2, 7)
    store.commit.return_value = Stored(replace(task, executor="gpu"), Receipt(1, 2, 9))
    with pytest.raises(ValueError, match="another request"):
        service.submit(task)


def test_commit_acknowledgement_lost_then_replayed(db, task):
    workers = MagicMock()
    workers.registry = {"cpu": WorkerType("cpu", "CPU", 256)}
    workers.compute.return_value = Receipt(2, 3, 4)
    service = Engine(task.dataset, ledger, workers)
    db.execute.return_value.fetchone.side_effect = [
        None,
        (task.dataset, task.executor, b"", 2, 3, 4, "desktop", None),
    ]
    db.execute.return_value.rowcount = 1
    db.transaction.return_value.__exit__.side_effect = psycopg.OperationalError("connection lost")
    with pytest.raises(CommitUncertain):
        service.submit(task)
    assert not service.pending
    assert service.submit(task) == Receipt(2, 3, 4)
    workers.compute.assert_called_once_with(task)
    db.transaction.assert_called_once()


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (psycopg.errors.UndefinedColumn(), UpgradeRequired),
        (psycopg.OperationalError(), StorageFailure),
        (FileNotFoundError(), StorageFailure),
    ],
)
def test_known_failures_before_commit(db, task, failure, expected):
    db.execute.side_effect = failure
    assert not ledger.ready()
    with pytest.raises(expected):
        ledger.lookup(task.key)
    with pytest.raises(expected):
        ledger.commit(Stored(task, Receipt(1, 2, 3)))


def test_provider_authority_is_per_negotiation(task):
    task = replace(task, executor="extension", input_ref=b"opaque")
    store, workers = MagicMock(), MagicMock()
    service = Engine(task.dataset, store, workers)
    workers.grant = Grant(("extension",), "lab")
    with pytest.raises(Draining):
        service.submit(task, Grant(("extension",), "lab"))
    store.lookup.assert_not_called()
    store.lookup.return_value = None
    with pytest.raises(PermissionError):
        service.submit(replace(task, executor="extension-gpu"), workers.grant)
    with pytest.raises(ValueError):
        service.submit(replace(task, input_ref=b""), workers.grant)
    store.lookup.assert_called_once_with(task.key)


@pytest.mark.parametrize(
    "failure",
    [psycopg.IntegrityError, psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected],
)
def test_explicit_commit_rejection_is_not_a_lost_reply(db, task, failure):
    db.execute.return_value.rowcount = 1
    db.transaction.return_value.__exit__.side_effect = failure()
    with pytest.raises(StorageFailure):
        ledger.commit(Stored(task, Receipt(1, 2, 3)))


def test_insert_count_alone_cannot_confirm_a_commit(db, task):
    db.execute.return_value.rowcount = 1
    tx = db.transaction.return_value.__enter__.return_value
    tx.status = psycopg.Transaction.Status.FAILED
    candidate = Stored(task, Receipt(1, 2, 3))
    with pytest.raises(CommitUncertain):
        ledger.commit(candidate)
    tx.status = psycopg.Transaction.Status.COMMITTED
    assert ledger.commit(candidate) == candidate
