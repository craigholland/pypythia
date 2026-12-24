"""Exercise snapshot and recovery on stopped disposable Windows installations only."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from test_exposure import attempt, offline
from test_live import cleanup, cli
from test_live_storage import DB, manage

from backend import backup as recovery
from backend.adapters import backup_files, database, exposure, exposure_mirror, maintenance, runtime
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.paths import Storage
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import Period, Reason, Routine
from backend.exposure import maintain
from backend.market_data import fixture
from backend.research_engine.exposure import Exposure, Recorded

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable PostgreSQL")


def select(monkeypatch, target):
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(target))


@pytest.fixture
def media(tmp_path, monkeypatch):
    select(monkeypatch, tmp_path / "source" / "Runtime")
    root = tmp_path / "disk"
    root.mkdir()
    monkeypatch.setattr(exposure_mirror, "independent", lambda *_: "verified-test")
    monkeypatch.setattr(recovery, "independent", exposure_mirror.independent)
    return root


def exercise(root, tmp_path, monkeypatch, *, physical=False):
    source = tmp_path / "source" / "Runtime"
    select(monkeypatch, source)
    first_id = uuid4()
    pending = str(uuid4())
    refusal = attempt()
    later = attempt(Reason.MIXED, 220, 230)
    opening = attempt(Reason.EVALUATION, 300, 400)
    try:
        version = manage("init")
        if physical:
            manage("enroll-exposure", "--backup-root", root)
        else:
            assert maintain(root).sequence == 0
        settings = runtime.read("settings.json")
        runtime.write("settings.json", settings | {"job_memory_limit_gib": 3})
        storage = Storage.configured(settings)
        service = Exposure(exposure, Mirror.enrolled(settings, storage))
        keys = backup_files.credentials(source)
        initial = cli("start")
        assert initial["database_ready"]
        with pytest.raises(ValueError, match="both locks"):
            recovery.backup()
        saved = cli("diagnose", "saved")
        cli("stop")
        second = manage("publish", "--offset", "3")
        with maintenance.administrator() as db:
            db.execute(
                "INSERT INTO diagnostics (submission_id,dataset,executor,input_ref,"
                "caller_scope,provider_id,row_count,checksum,worker_pid) VALUES "
                "(%s,%s,'quartz',%s,'provider','lab',1,3,5)",
                (first_id, second, b"opaque"),
            )
        request = {"submission_id": pending, "dataset": version, "executor": "cpu"}
        (source / "Requests/request-pending.json").write_text(json.dumps(request))
        for name in ("ready.json", "intent.json", "rejection.json"):
            (source / "State" / name).write_text('{"launch":"stale"}')
        assert service.record(refusal) == Recorded.REFUSED
        identity = manage("backup") if physical else recovery.backup()
        folder = root / "Sets" / identity
        assert not list(folder.rglob("history.sqlite3"))
        assert not (folder / "Runtime/Credentials").exists()
        assert backup_files.verified(folder, identity)["checkpoint"]["sequence"] == 1
        with monkeypatch.context() as elsewhere:
            alt = tmp_path / "premature" / "Runtime"
            select(elsewhere, alt)
            with pytest.raises(ValueError, match="Isolate"):
                recovery.restore(root, identity, (Period(600, 700),))
            assert not alt.exists()
        with monkeypatch.context() as disconnected:
            disconnected.setattr(exposure_mirror, "independent", offline)
            assert service.record(later) == Recorded.REFUSED
            assert service.record(Routine.DEVELOPMENT) == Recorded.ROUTINE
            with pytest.raises(ExposureFailure):
                service.reconcile()
            pending_history = exposure.snapshot()
            assert later in pending_history.events
            assert pending_history.checkpoint.sequence == 1
        assert service.reconcile().checkpoint.sequence == 2
        assert service.record(later) == Recorded.REFUSED
        assert service.record(opening) == Recorded.OPENED
        assert service.reconcile().checkpoint.sequence == 3
    finally:
        cleanup(source, DB)
    # Move only this stopped disposable installation aside. The restore cannot use its files.
    assert source.parent.resolve().parent == tmp_path.resolve()
    isolated = tmp_path / "unavailable"
    assert not isolated.exists()
    source.parent.rename(isolated)
    target = Storage(tmp_path / "new" / "Control", tmp_path / "pg", tmp_path / "data")
    select(monkeypatch, target.runtime)
    target.datasets.mkdir()
    risk = Period(600, 700)
    try:
        if physical:
            result = manage(
                "restore",
                "--backup-root",
                root,
                "--set",
                identity,
                "--postgresql",
                target.postgresql,
                "--datasets",
                target.datasets,
                "--at-risk-us",
                "600",
                "700",
            )
            assert "Committed 1, pending 1" in result
        else:
            assert recovery.restore(
                root, identity, (risk,), target.postgresql, target.datasets
            ) == {"committed": 1, "pending": 1}
        cfg = runtime.read("settings.json")
        assert cfg["runtime_id"] == settings["runtime_id"]
        assert cfg["cluster_id"] != settings["cluster_id"]
        assert cfg["job_memory_limit_gib"] == 3
        assert Storage.configured(cfg) == target
        assert backup_files.credentials(target.runtime) == keys
        assert runtime.read("active.json") == {"version": version}
        for v in (version, second):
            fixture.resolve(target.datasets, v)
        assert cli("status")["state"] == "stopped"
        state = runtime.read("state.json")
        assert not ({"launch", "backend_pid", "supervisor_pid"} & state.keys())
        for name in ("ready.json", "intent.json", "rejection.json"):
            assert not (target.runtime / "State" / name).exists()
        history = exposure.snapshot()
        assert {refusal, later, opening} <= set(history.events)
        assert len(history.events) == history.checkpoint.sequence == 4
        assert history.opened(opening.period) and history.opened(risk)
        assert not history.opened(later.period)
        with runtime.connection() as db:
            assert db.execute(
                "SELECT caller_scope,provider_id,input_ref FROM diagnostics WHERE submission_id=%s",
                (first_id,),
            ).fetchone() == ("provider", "lab", b"opaque")
            assert db.execute("SELECT count(*) FROM diagnostics").fetchone() == (2,)
        assert cli("start")["launch"] != initial["launch"]
        assert cli("receipt", "saved") == saved
        assert cli("diagnose", "pending")["submission_id"] == pending
        cli("stop")
    finally:
        cleanup(target.runtime, DB, target.postgresql)


def test_stale_backup_preserves_history_and_request_identity(media, tmp_path, monkeypatch):
    exercise(media, tmp_path, monkeypatch)


@pytest.mark.skipif(not os.getenv("PYPYTHIA_TEST_BACKUP_PARENT"), reason="opt-in independent disk")
def test_separate_physical_disk(tmp_path, monkeypatch):
    parent = Path(os.environ["PYPYTHIA_TEST_BACKUP_PARENT"])
    if not parent.is_absolute():
        pytest.fail("Supply an absolute backup parent")
    backup_files.ordinary(parent, directory=True)
    with TemporaryDirectory(prefix="synthetic-recovery-", dir=parent) as name:
        folder = Path(name).resolve(strict=True)
        assert folder.parent == parent and folder.name.startswith("synthetic-recovery-")
        exercise(folder, tmp_path, monkeypatch, physical=True)
    assert not folder.exists()


def test_missing_and_interrupted_reconciliation_remain_fenced(media, tmp_path, monkeypatch):
    source = tmp_path / "source" / "Runtime"
    risk = Period(123, 456)
    try:
        manage("init")
        maintain(media)
        identity = recovery.backup()
    finally:
        cleanup(source, DB)
    original = Mirror.merge

    def lost(self, *args):
        original(self, *args)
        raise ExposureFailure

    for fault in (offline, lost, None):
        target = tmp_path / str(uuid4()) / "Runtime"
        select(monkeypatch, target)
        try:
            if fault:
                with monkeypatch.context() as patch:
                    patch.setattr(Mirror, "merge", fault)
                    with pytest.raises(ExposureFailure):
                        recovery.restore(media, identity, (risk,))
                assert runtime.read("settings.json")["phase"] == "building"
                assert not (target.parent / "PostgreSQL/Data/postmaster.pid").exists()
                manage("start")
                with maintenance.administrator() as db:
                    assert db.execute(
                        "SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia_app'"
                    ).fetchone() == (False,)
                    assert db.execute("SELECT reason FROM exposure_events").fetchall() == [
                        ("uncertain",)
                    ]
                assert Exposure(exposure, None).record(Routine.DEVELOPMENT) is Recorded.ROUTINE
            else:
                recovery.restore(media, identity, (risk,))
                history = exposure.snapshot()
                assert len(history.events) == 1 and history.opened(risk)
                assert history.checkpoint.sequence == 1
        finally:
            cleanup(target, DB)


def test_changed_source_or_unrecognized_database_is_not_published(media, tmp_path, monkeypatch):
    source = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        with pytest.raises(ExposureFailure, match="Enroll"):
            recovery.backup()
        maintain(media)
        original = backup_files.capture

        def changing(storage, folder, markets):
            files = original(storage, folder, markets)
            cfg = runtime.read("settings.json")
            runtime.write("settings.json", cfg | {"workers": cfg["workers"] + 1})
            return files

        with monkeypatch.context() as changed:
            changed.setattr(backup_files, "capture", changing)
            with pytest.raises(ValueError, match="changed during"):
                recovery.backup()
        with maintenance.administrator() as db:
            db.execute("CREATE TABLE unexpected (id int)")
        with pytest.raises(ValueError, match="Unsupported"):
            recovery.backup()
        assert all(p.name.startswith(".partial-") for p in (media / "Sets").iterdir())
    finally:
        cleanup(source, DB)


@pytest.mark.parametrize(
    "fault", ["startup", "settings", "credential", "request", "login", "publish"]
)
def test_failed_restore_never_leaves_a_running_or_changed_target(
    media, tmp_path, monkeypatch, fault
):
    source = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        identity = recovery.backup()
    finally:
        cleanup(source, DB)
    target = tmp_path / "trial" / "Runtime"
    select(monkeypatch, target)
    marker = target.parent / "PostgreSQL" / "Data" / "postmaster.pid"
    original = database.pgctl
    failure = TimeoutError("lost PostgreSQL startup acknowledgment")

    def lose_start(action):
        original(action)
        if action == "start":
            assert marker.exists()
            raise failure

    merge = Mirror.merge
    locked = recovery.tables.locked
    write = runtime.write

    @contextmanager
    def interrupted_login():
        with locked() as db:
            yield db
        raise TimeoutError("lost login commit acknowledgment")

    def interrupted_publish(name, value):
        write(name, value)
        if name == "settings.json" and value["phase"] == "active":
            raise TimeoutError("lost settings confirmation")

    def change(self, *args):
        result = merge(self, *args)
        if fault == "credential":
            (target / "Credentials" / "token").write_text("a" * 64)
        elif fault == "settings":
            runtime.write("settings.json", runtime.read("settings.json") | {"workers": 17})
        else:
            (target / "Requests" / "request-new.json").write_text(
                json.dumps(
                    {
                        "dataset": runtime.read("active.json")["version"],
                        "executor": "cpu",
                        "submission_id": str(uuid4()),
                    }
                )
            )
        return result

    try:
        with monkeypatch.context() as patch:
            if fault == "startup":
                patch.setattr(database, "pgctl", lose_start)
                with pytest.raises(TimeoutError) as lost:
                    recovery.restore(media, identity, (Period(120, 220),))
                assert lost.value is failure
            elif fault in {"login", "publish"}:
                if fault == "login":
                    patch.setattr(recovery.tables, "locked", interrupted_login)
                else:
                    patch.setattr(runtime, "write", interrupted_publish)
                with pytest.raises(TimeoutError, match="lost"):
                    recovery.restore(media, identity, (Period(120, 220),))
            else:
                patch.setattr(Mirror, "merge", change)
                with pytest.raises(ValueError, match="changed"):
                    recovery.restore(media, identity, (Period(120, 220),))
        assert not marker.exists()
        assert runtime.read("settings.json")["phase"] == "building"
        if fault != "startup":
            manage("start")
            with maintenance.administrator() as db:
                assert db.execute(
                    "SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia_app'"
                ).fetchone() == (False,)
    finally:
        cleanup(target, DB)
