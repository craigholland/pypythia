"""Faults on synthetic metadata only. All SQLite streams are disposable test files."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend import exposure as composition
from backend.adapters import exposure_mirror, exposure_volume
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.paths import Storage
from backend.domain.errors import ExposureConflict, ExposureFailure
from backend.domain.exposure import AccessEvent, AccessHistory, Checkpoint, Period, Reason, Routine
from backend.research_engine.exposure import Exposure, Recorded


def attempt(reason=Reason.PROTECTED, start=100, end=200):
    return AccessEvent(uuid4(), "desktop", "EURGBP", Period(start, end), "v1", "s1", 900, reason)


class Local:
    def __init__(self):
        self.items = {}
        self.tip = None

    def append(self, item):
        if self.items.setdefault(item.event_id, item) != item:
            raise ExposureConflict

    def snapshot(self):
        return AccessHistory(tuple(self.items.values()), self.tip)

    def accept(self, history):
        for item in history.events:
            self.append(item)
        if history.checkpoint:
            self.tip = history.checkpoint


@pytest.fixture
def disk(tmp_path, monkeypatch):
    storage = Storage(*(tmp_path / name for name in ("runtime", "pg", "datasets")))
    monkeypatch.setattr(exposure_mirror, "independent", lambda *_: "independent-test")
    settings = {"runtime_id": "test", "exposure_mirror": Mirror.create(tmp_path, storage, "test")}
    return Mirror.enrolled(settings, storage)


def offline(*args):
    raise ExposureFailure


def routine_and_denied(service, expected=Recorded.REFUSED):
    for task in Routine:
        assert service.record(task) is Recorded.ROUTINE
    assert service.record(attempt()) is expected


@pytest.mark.parametrize(
    "start,end", [(0, 0), (2, 1), (False, 1), (2, 3.0), (-(2**63) - 1, 1), (1, 2**63)]
)
def test_half_open_signed_microseconds(start, end):
    with pytest.raises(ValueError):
        Period(start, end)


@pytest.mark.parametrize("reason", list(Reason))
def test_metadata_only_and_overlapping_group(disk, reason):
    local = Local()
    service = Exposure(local, disk)
    for task in Routine:
        assert service.record(task) is Recorded.ROUTINE
    assert local.snapshot() == AccessHistory(())
    item = attempt(reason)
    opened = reason in {Reason.MANUAL, Reason.ACCIDENTAL, Reason.UNCERTAIN, Reason.EVALUATION}
    assert service.record(item) is (Recorded.OPENED if opened else Recorded.REFUSED)
    history = service.reconcile()
    assert history.events == (item,)
    for period in (Period(0, 101), Period(150, 151), Period(199, 201), Period(100, 200)):
        assert history.opened(period) is opened
    assert not history.opened(Period(200, 201)) and not history.opened(Period(-1, 100))
    for kw in (
        {"instrument": "other"},
        {"caller": ""},
        {"reason": "unknown"},
        {"version": "a" * 129},
    ):
        with pytest.raises(ValueError):
            replace(item, **kw)


def test_no_writer_for_routine_and_no_media_for_refusal():
    service = Exposure(object(), object())
    for task in Routine:
        assert service.record(task) is Recorded.ROUTINE
    local = Local()
    service = Exposure(local, object())
    routine_and_denied(service)
    assert len(local.items) == 1
    assert Exposure(local, None).record(attempt(Reason.ACCIDENTAL)) is Recorded.UNCONFIRMED
    assert local.snapshot().opened(Period(101, 102))


def test_local_outage_and_simultaneous_failure(disk, monkeypatch):
    local = Local()
    service = Exposure(local, disk)
    first, second = attempt(Reason.MANUAL), attempt(Reason.ACCIDENTAL, 300, 500)
    with monkeypatch.context() as broken:
        broken.setattr(local, "append", offline)
        routine_and_denied(service, Recorded.REFUSAL_FAILED)
        assert service.record(first) is Recorded.UNCONFIRMED
        assert disk.merge(AccessHistory(())).events == (first,)
        broken.setattr(exposure_mirror, "independent", offline)
        assert service.record(second) is Recorded.UNCONFIRMED
        assert service.record(replace(second, caller="other")) is Recorded.UNCONFIRMED
    assert not local.items
    assert set(service.reconcile().events) == {first, second}
    assert set(local.items.values()) == {first, second}


@pytest.mark.parametrize("lost", ["local", "independent", "checkpoint"])
def test_ack_lost_after_commit(disk, monkeypatch, lost):
    local = Local()
    service = Exposure(local, disk)
    item = attempt(Reason.EVALUATION)
    obj, name = {
        "local": (local, "append"),
        "independent": (Mirror, "merge"),
        "checkpoint": (local, "accept"),
    }[lost]
    original = getattr(obj, name)

    def lose(*args):
        original(*args)
        raise ExposureFailure

    with monkeypatch.context() as broken:
        broken.setattr(obj, name, lose)
        assert service.record(item) is Recorded.UNCONFIRMED
        assert local.snapshot().opened(item.period)
        routine_and_denied(
            service, Recorded.REFUSAL_FAILED if lost == "local" else Recorded.REFUSED
        )
    restarted = Exposure(local, disk)
    assert restarted.record(item) is Recorded.OPENED
    assert restarted.reconcile().checkpoint.sequence == 2


def test_slow_disk_does_not_hold_reader_or_refusal(disk, monkeypatch):
    local = Local()
    service = Exposure(local, disk)
    entered, release = Event(), Event()

    def stall(*args):
        entered.set()
        assert release.wait(10)
        return disk.volume

    monkeypatch.setattr(exposure_mirror, "independent", stall)
    with ThreadPoolExecutor(max_workers=2) as pool:
        opening = pool.submit(service.record, attempt(Reason.EVALUATION))
        try:
            assert entered.wait(3)
            pool.submit(routine_and_denied, service).result(timeout=2)
            assert not opening.done()
        finally:
            release.set()
        assert opening.result(timeout=5) is Recorded.OPENED
    assert service.reconcile().checkpoint.sequence == 2


@pytest.mark.parametrize("fault", ["removed", "swapped", "readonly", "missing"])
def test_reconnect_pending_refusal_without_duplicates(disk, monkeypatch, fault):
    local = Local()
    service = Exposure(local, disk)
    file = disk.path
    with monkeypatch.context() as broken:
        if fault == "removed":
            broken.setattr(exposure_mirror, "independent", offline)
        elif fault == "swapped":
            broken.setattr(exposure_mirror, "independent", lambda *_: "replacement")
        elif fault == "readonly":
            file.chmod(0o444)
        else:
            moved = file.rename(file.with_suffix(".away"))
        try:
            routine_and_denied(service)
            with pytest.raises(ExposureFailure):
                service.reconcile()
            if fault == "missing":
                assert not file.exists()
            assert not local.snapshot().opened(Period(100, 200))
            assert service.record(attempt(Reason.MANUAL)) is Recorded.UNCONFIRMED
        finally:
            if fault == "missing":
                moved.rename(file)
            if fault == "readonly":
                file.chmod(0o600)
    restarted = Exposure(local, disk)
    assert restarted.reconcile() == restarted.reconcile()
    assert local.tip.sequence == 2
    assert local.snapshot().opened(Period(101, 102))


def test_transaction_rollback_and_conflicting_replay(disk):
    local = Local()
    service = Exposure(local, disk)
    first, second = attempt(), attempt()
    local.append(first)
    local.append(second)
    with closing(sqlite3.connect(disk.path, isolation_level=None)) as db:
        db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON events WHEN NEW.sequence=2
                    BEGIN SELECT RAISE(ABORT, 'interrupt'); END""")
        with pytest.raises(ExposureFailure):
            service.reconcile()
        assert local.tip is None and db.execute("SELECT * FROM events").fetchall() == []
        db.execute("DROP TRIGGER interrupt")
    history = service.reconcile()
    assert history.events == (first, second)
    assert service.record(replace(first, reason=Reason.EVALUATION)) is Recorded.UNCONFIRMED
    assert service.record(replace(first, caller="other")) is Recorded.REFUSAL_FAILED
    with pytest.raises(ExposureFailure):
        disk.merge(AccessHistory((attempt(), replace(first, version="v2"))))
    assert service.reconcile() == history


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM events WHERE sequence=1",
        "DELETE FROM events WHERE sequence=2",
        "UPDATE events SET payload=replace(payload,'v1','v2')",
        "UPDATE events SET digest='x'",
        "UPDATE tip SET sequence=1",
    ],
)
def test_damaged_mirror_cannot_certify_restore(disk, sql):
    history = disk.merge(AccessHistory((attempt(), attempt())))
    with closing(sqlite3.connect(disk.path, isolation_level=None)) as db:
        db.execute(sql)
    with pytest.raises(ExposureFailure):
        disk.merge(history)
    local = Local()
    risk = attempt(Reason.UNCERTAIN)
    with pytest.raises(ExposureFailure):
        Exposure(local, disk).restore((risk,), survivor=history)
    assert local.snapshot().opened(risk.period)


def test_stale_mirror_prefix_or_swapped_stream(disk):
    empty = disk.path.read_bytes()
    history = disk.merge(AccessHistory((attempt(),)))
    with pytest.raises(ExposureFailure):
        replace(disk, stream="different").merge(AccessHistory(()))
    with pytest.raises(ExposureFailure):
        disk.merge(AccessHistory((), Checkpoint(1, "f" * 64)))
    disk.path.write_bytes(empty)
    with pytest.raises(ExposureFailure):
        disk.merge(history)
    assert disk.path.read_bytes() == empty


def test_restore_union_and_conservative_unknown_tail(disk):
    original = Local()
    service = Exposure(original, disk)
    original.append(attempt())
    old = service.reconcile()
    opening = attempt(Reason.EVALUATION, 300, 400)
    assert service.record(opening) is Recorded.OPENED
    original.append(attempt(Reason.MANUAL, 500, 600))
    risk = attempt(Reason.UNCERTAIN, 500, 700)
    for survivor in (original.snapshot(), None):
        restored = Local()
        restored.accept(old)
        recover = Exposure(restored, disk)
        with pytest.raises(ValueError):
            recover.restore((), survivor=survivor)
        merged = recover.restore((risk,), survivor=survivor)
        assert not merged.opened(Period(100, 200))
        assert merged.opened(Period(299, 301)) and merged.opened(Period(501, 502))
        assert merged.opened(Period(650, 660)) is (survivor is None)
        assert recover.restore((risk,), survivor=survivor) == merged
        routine_and_denied(recover)


def test_retries_in_background_on_reconnect(disk, monkeypatch):
    local = Local()
    local.append(attempt())
    statuses = []
    lost, synced = Event(), Event()

    def notice(name, available):
        assert name == "exposure_mirror"
        statuses.append(available)
        (synced if available else lost).set()

    def probe(*args):
        if not lost.is_set():
            raise ExposureFailure
        return disk.volume

    monkeypatch.setattr(exposure_mirror, "independent", probe)
    monkeypatch.setattr(composition.runtime, "event", notice)
    monkeypatch.setattr(composition, "exposure", local)
    monkeypatch.setattr(Mirror, "enrolled", lambda *_: disk)
    with composition.mirroring({"exposure_mirror": {}}, disk.storage, 0.02):
        assert synced.wait(5)
    assert statuses == [False, True] and local.tip.sequence == 1


@pytest.mark.parametrize("kind", ["separate", "same-number", "same-id", "missing", "unknown"])
def test_physical_disk_mapping(monkeypatch, tmp_path, kind):
    drives = iter("BKCK")
    monkeypatch.setattr(exposure_volume, "_drive", lambda *_: next(drives))
    rows = [
        {"drive": letter, "number": i, "id": str(i), "volume": "volume-" + letter}
        for i, letter in enumerate("BCK")
    ]
    if kind == "same-number":
        rows[2]["number"] = 0
    if kind == "same-id":
        rows[1]["id"] = "0"
    if kind == "missing":
        rows.pop()
    if kind == "unknown":
        rows[0]["id"] = ""
    monkeypatch.setattr(
        exposure_volume.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps(rows))
    )
    storage = Storage(tmp_path, tmp_path, tmp_path)
    if kind == "separate":
        assert len(exposure_volume.independent(tmp_path, storage)) == 64
    else:
        with pytest.raises(ExposureFailure):
            exposure_volume.independent(tmp_path, storage)


def test_reject_same_drive_without_probing(tmp_path):
    with pytest.raises(ExposureFailure, match="separate physical disk"):
        exposure_volume.independent(tmp_path, Storage(tmp_path, tmp_path, tmp_path))
