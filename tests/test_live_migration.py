"""Opt in with a separately built, clean 0.3.0 checkout. All installations are disposable."""

import json
import os
import sqlite3
import subprocess as sp
import uuid
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import psycopg
import pytest
from test_live import BIN, cleanup, cli
from test_live_storage import DB, manage

from backend.adapters import database as cluster
from backend.adapters import migration
from backend.adapters.journal import observed
from backend.adapters.maintenance import administrator, load
from backend.adapters.paths import Storage
from backend.adapters.runtime import connection, read
from backend.market_data import fixture

RELEASE = "9c1d88cc7c3209c7849576604a70137c676642ea"
pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1" or not os.getenv("PYPYTHIA_LEGACY_ROOT"),
    reason="requires isolated Windows runtime and a built 0.3.0 checkout",
)


def database_state():
    with administrator() as db:
        return (
            db.execute("SELECT xmin,* FROM diagnostics ORDER BY submission_id").fetchall(),
            db.execute("SELECT xmin,* FROM schema_history ORDER BY version").fetchall(),
            db.execute("SELECT rolname,rolcanlogin FROM pg_roles ORDER BY rolname").fetchall(),
        )


def interrupted_stage(source, pending, monkeypatch):
    target = Storage.new(None, None)
    named = source / "Requests/request-interrupted.json"
    saved = named.read_bytes()
    temp = named.with_name(f"{pending}.tmp")
    temp.hardlink_to(named)
    control = cluster._control

    def lost_stop(action, storage, cfg):
        control(action, storage, cfg)
        if action == "stop":
            raise TimeoutError("Lost stop acknowledgment")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(cluster, "_control", lost_stop)
            with pytest.raises(ValueError, match="unfinished request files") as caught:
                migration.stage(source, target)
        assert cluster.RecoveryNote.STOP in caught.value.__notes__
        assert not (target.data / "postmaster.pid").exists()
        assert temp.samefile(named) and named.stat().st_nlink == 2
        assert temp.stem == json.loads(named.read_bytes())["submission_id"]
        assert temp.read_bytes() == saved
        temp.unlink()
        assert named.read_bytes() == saved
    finally:
        cleanup(target.runtime, DB)


def test_release_migration(tmp_path, monkeypatch):
    release = Path(os.environ["PYPYTHIA_LEGACY_ROOT"]).resolve(strict=True)
    assert sp.check_output(["git", "rev-parse", "HEAD"], cwd=release, text=True).strip() == RELEASE
    assert not sp.check_output(["git", "status", "--porcelain"], cwd=release)
    binary = release / "target/debug/pythia.exe"
    database = [release / ".venv/Scripts/python.exe", "-m", "backend.database"]
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "false")
    source = tmp_path / "old/Runtime"
    target = tmp_path / "new/Runtime"
    retired = tmp_path / "trial/Runtime"
    provider = uuid.uuid4()
    pending = str(uuid.uuid4())

    def select(path):
        monkeypatch.setenv("PYPYTHIA_RUNTIME", str(path))

    def old(*args):
        return json.loads(sp.check_output([binary, *args], cwd=release, timeout=55))

    def old_database(action):
        sp.run([*database, action], check=True, cwd=release, capture_output=True, timeout=55)

    select(source)
    try:
        old_database("init")
        original = read("settings.json")
        settings = source / "Config/settings.json"
        settings.write_text(json.dumps(original | {"job_memory_limit_gib": 3}))
        first = old("start")
        receipt = old("diagnose", "retained")
        version = first["dataset"]
        select(retired)
        assert "both locks" in manage("stage", "--source", source, error=True)
        assert not retired.exists()
        select(source)
        old("stop")
        with administrator(source, legacy=True) as db:
            db.execute(
                "INSERT INTO diagnostics (submission_id,dataset,executor,input_ref,"
                "caller_scope,provider_id,row_count,checksum,worker_pid) VALUES "
                "(%s,%s,'quartz',%s,'provider','sample-lab',1,3,5)",
                (provider, version, b"ref"),
            )
        (source / "Requests/request-interrupted.json").write_text(
            json.dumps({"submission_id": pending, "dataset": version, "executor": "cpu"})
        )
        select(tmp_path / "interrupted/Runtime")
        interrupted_stage(source, pending, monkeypatch)
        select(retired)
        try:
            manage("stage", "--source", source)
            assert read("settings.json")["phase"] == "staged"
            assert sp.run([BIN, "start"], capture_output=True, timeout=8).returncode
            assert "active installation" in manage("upgrade", error=True)
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(
                    host="127.0.0.1",
                    port=read("settings.json")["pgport"],
                    user="pythia_app",
                    dbname="research_v2",
                    password=(retired / "Credentials/db.password").read_text(),
                )
            old_request = source / "Requests/request-interrupted.json"
            saved = old_request.read_bytes()
            old_request.write_bytes(saved + b" ")
            assert "Source changed" in manage("cutover", error=True)
            old_request.write_bytes(saved)
            manage("rollback")
            assert read("settings.json")["phase"] == "retired"
            assert "unactivated" in manage("cutover", error=True)
        finally:
            cleanup(retired, DB)

        select(source)
        assert old("start")["database_ready"]
        assert old("receipt", "retained") == receipt
        old("stop")
        # Model a final start and stop whose SQLite writes were still pending at shutdown.
        state = read("state.json")
        started, stopped = [
            asdict(observed(kind, state["launch"]))
            for kind in ("backend_started", "backend_stopped")
        ]
        state.update(pending_transitions=[started], transition=stopped, history_incomplete=True)
        (source / "State/state.json").write_text(json.dumps(state))
        select(target)
        try:
            manage("stage", "--source", source)
            assert read("migration.json")["snapshot"]["requests"] == {
                "request-retained.json": "committed",
                "request-interrupted.json": "pending",
            }
            password = target / "Credentials/db.password"
            original_password = password.read_bytes()
            password.write_bytes(b"changed")
            assert "credentials" in manage("cutover", error=True)
            password.write_bytes(original_password)
            manage("cutover")
            current = read("settings.json")
            assert current["job_memory_limit_gib"] == 3
            assert current["runtime_id"] == original["cluster_id"] != current["cluster_id"]
            assert Path(current["roots"]["runtime"]) == target
            assert current["pgport"] != original["pgport"]
            assert read("state.json") == {
                "state": "stopped",
                "pending_transitions": [started, stopped],
                "history_incomplete": True,
            }
            assert not (target / "State/ready.json").exists()
            assert (target / "State/events.sqlite3").read_bytes() == (
                source / "State/events.sqlite3"
            ).read_bytes()
            fixture.resolve(target.parent / "Datasets", version)
            with administrator(source, legacy=True) as db:
                assert db.execute(
                    "SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia'"
                ).fetchone() == (False,)
            with connection() as db:
                assert db.execute(
                    "SELECT caller_scope,provider_id,input_ref FROM diagnostics WHERE submission_id=%s",
                    (provider,),
                ).fetchone() == ("provider", "sample-lab", b"ref")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute("DELETE FROM diagnostics")
            assert cli("start")["launch"] != first["launch"]
            cli("stop")
            assert read("state.json")["history_incomplete"]
            with closing(sqlite3.connect(target / "State/events.sqlite3")) as journal:
                for item in (started, stopped):
                    assert journal.execute(
                        "SELECT kind,launch FROM events WHERE event_id=?", (item["event_id"],)
                    ).fetchall() == [(item["kind"], item["launch"])]
            before = database_state()
            assert not old("start")["database_ready"]
            denied = sp.run(
                [binary, "diagnose", "retained"], cwd=release, capture_output=True, timeout=15
            )
            assert denied.returncode and b"Database unavailable" in denied.stderr
            old("stop")
            assert database_state() == before
            assert cli("start")["launch"] != first["launch"]
            assert cli("receipt", "retained") == receipt
            assert cli("diagnose", "interrupted")["submission_id"] == pending
            cli("stop")
            after = database_state()
            assert len(after[0]) == len(before[0]) + 1
            assert "unactivated" in manage("rollback", error=True)
            assert database_state() == after
        finally:
            cleanup(target, DB)
    finally:
        select(source)
        try:
            state = source / "State/state.json"
            if state.exists() and load(state)["state"] in ("running", "starting", "recovering"):
                old("stop")
        finally:
            if (source.parent / "PostgreSQL/Data/postmaster.pid").exists():
                old_database("stop")
