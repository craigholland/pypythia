"""Exercise durable history in one disposable cluster. Never select an installed runtime."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from test_exposure import attempt, offline, routine_and_denied
from test_live import cleanup
from test_live_storage import DB, manage

from backend.adapters import exposure, exposure_mirror, maintenance, runtime
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.paths import Storage
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import INSTRUMENTS, AccessHistory, Checkpoint, Period, Reason
from backend.exposure import maintain
from backend.research_engine.exposure import Exposure, Recorded

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable PostgreSQL")


def restore_tables(db, archive):
    # Only the two append-only tables inside the fixture's validated test cluster.
    environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    environment["PGPASSWORD"] = db.info.password
    db.execute("TRUNCATE exposure_events, exposure_checkpoints")
    subprocess.run(
        [
            Path(runtime.read("settings.json")["bin"]) / "pg_restore.exe",
            "-w",
            "--single-transaction",
            "-h",
            "127.0.0.1",
            "-p",
            str(db.info.port),
            "-U",
            db.info.user,
            "-d",
            db.info.dbname,
            "--data-only",
            "-t",
            "exposure_events",
            "-t",
            "exposure_checkpoints",
            archive,
        ],
        env=environment,
        check=True,
        timeout=45,
    )


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "Runtime"
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(root))
    try:
        manage("init")
        yield root
    finally:
        cleanup(root, DB)


def test_older_backup_with_newer_independent_opening(live, tmp_path, monkeypatch):
    assert "separate physical disk" in manage(
        "enroll-exposure", "--backup-root", str(tmp_path), error=True
    )
    assert not (tmp_path / "Exposure").exists()
    monkeypatch.setattr(exposure_mirror, "independent", lambda *_: "simulated-media")
    assert maintain(tmp_path).sequence == 0
    with pytest.raises(ExposureFailure, match="replace"):
        maintain(tmp_path)
    config = runtime.read("settings.json")
    mirror = Mirror.enrolled(config, Storage.configured(config))
    service = Exposure(exposure, mirror)
    refusal = attempt()
    with monkeypatch.context() as removed:
        removed.setattr(exposure_mirror, "independent", offline)
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(service.record, [refusal] * 8)) == [Recorded.REFUSED] * 8
        with pytest.raises(ExposureFailure):
            maintain(None)
        assert exposure.snapshot().events == (refusal,)
        assert exposure.snapshot().checkpoint.sequence == 0
    prefix = maintain(None)
    assert prefix.sequence == 1 and not exposure.snapshot().opened(refusal.period)
    with maintenance.exclusive(live), maintenance.administrator() as db:
        maintenance.backup(db)
        (archive,) = (live / "State").glob("pre-upgrade-*.dump")
        newer = attempt(Reason.EVALUATION, 300, 400)
        assert service.record(newer) is Recorded.OPENED
        assert service.record(newer) is Recorded.OPENED
        assert service.record(replace(newer, version="v2")) is Recorded.UNCONFIRMED
        assert exposure.snapshot().checkpoint.sequence == 2
        restore_tables(db, archive)
        old = exposure.snapshot()
        assert old.events == (refusal,) and old.checkpoint == prefix
        risk = attempt(Reason.UNCERTAIN, 600, 700)
        restored = Exposure(exposure, mirror).restore((risk,), survivor=None)
        assert restored.checkpoint.sequence == 3
        assert exposure.snapshot().checkpoint == restored.checkpoint
        assert set(exposure.snapshot().events) == {refusal, newer, risk}
        for pair in INSTRUMENTS:
            relabeled = replace(
                attempt(start=399, end=500), instrument=pair, version="v2", split_revision="revised"
            )
            assert service.record(relabeled) is Recorded.REFUSED
            assert exposure.snapshot().opened(relabeled.period)
        assert exposure.snapshot().opened(Period(600, 620))
        assert not exposure.snapshot().opened(Period(400, 600))
        assert not exposure.snapshot().opened(refusal.period)
        routine_and_denied(service)
        assert service.reconcile().checkpoint.sequence == 8


def test_application_cannot_rewrite_or_erase_evidence(live):
    with runtime.connection() as db:
        for table in ("exposure_events", "exposure_checkpoints"):
            for command in ("UPDATE", "DELETE", "TRUNCATE"):
                assert db.execute(
                    "SELECT has_table_privilege(current_user, %s, %s)", (table, command)
                ).fetchone() == (False,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("DELETE FROM exposure_events")
    with maintenance.exclusive(live), maintenance.administrator() as admin:
        admin.execute("REVOKE INSERT ON exposure_events FROM pythia_app")
        try:
            routine_and_denied(Exposure(exposure, None), Recorded.REFUSAL_FAILED)
        finally:
            admin.execute("GRANT INSERT ON exposure_events TO pythia_app")


@pytest.mark.parametrize("operation", ["refusal", "opening", "restore"])
def test_connection_lost_between_insert_and_commit(live, tmp_path, monkeypatch, operation):
    monkeypatch.setattr(exposure_mirror, "independent", lambda *_: "simulated-media")
    assert maintain(tmp_path).sequence == 0
    settings = runtime.read("settings.json")
    disk = Mirror.enrolled(settings, Storage.configured(settings))
    service = Exposure(exposure, disk)
    item = attempt(
        {"refusal": Reason.PROTECTED, "opening": Reason.EVALUATION, "restore": Reason.UNCERTAIN}[
            operation
        ],
        800,
        900,
    )
    original = exposure._append

    def disconnect(db, event):
        original(db, event)
        if event == item:
            db.close()

    with monkeypatch.context() as fault:
        fault.setattr(exposure, "_append", disconnect)
        if operation == "restore":
            with pytest.raises(ExposureFailure):
                service.restore((item,), survivor=None)
        else:
            expected = Recorded.REFUSAL_FAILED if operation == "refusal" else Recorded.UNCONFIRMED
            assert service.record(item) is expected
    assert item not in exposure.snapshot().events
    if operation == "opening":
        assert disk.merge(AccessHistory(())).events == (item,)
    if operation == "restore":
        assert service.restore((item,), survivor=None).opened(item.period)
    else:
        assert service.record(item) is (
            Recorded.REFUSED if operation == "refusal" else Recorded.OPENED
        )
    assert service.reconcile().events == (item,)


@pytest.mark.parametrize("invalid", ["restored", "surviving"])
def test_restore_checks_both_prefixes_before_advancing(live, tmp_path, monkeypatch, invalid):
    monkeypatch.setattr(exposure_mirror, "independent", lambda *_: "simulated-media")
    maintain(tmp_path)
    settings = runtime.read("settings.json")
    disk = Mirror.enrolled(settings, Storage.configured(settings))
    first = disk.merge(AccessHistory((attempt(),)))
    second = disk.merge(AccessHistory((attempt(),)))
    third = disk.merge(AccessHistory((attempt(),)))
    if invalid == "restored":
        first = replace(first, checkpoint=Checkpoint(1, "f" * 64))
    else:
        second = replace(second, checkpoint=Checkpoint(2, "f" * 64))
    exposure.accept(first)
    risk = attempt(Reason.UNCERTAIN, 300, 400)
    with pytest.raises(ExposureFailure):
        Exposure(exposure, disk).restore((risk,), survivor=second)
    history = exposure.snapshot()
    assert history.checkpoint == first.checkpoint
    assert history.opened(risk.period)
    assert disk.merge(AccessHistory(())) == third
