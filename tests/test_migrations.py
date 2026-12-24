"""Exercise maintenance guards, rollback of interrupted DDL and subsequent in-place upgrades."""

import hashlib
import json
import os
from types import SimpleNamespace

import psycopg
import pytest
from test_live import cleanup
from test_live_storage import DB, manage

from backend.adapters import maintenance, schema
from backend.adapters.migration import source_storage
from backend.adapters.native import take_lock
from backend.adapters.paths import Storage
from backend.adapters.runtime import connection


@pytest.mark.parametrize(
    "rows",
    [
        schema.history()[1:],
        [(1, "changed")],
        [*schema.history(), (len(schema.STEPS) + 1, "future")],
    ],
)
def test_refuse_incompatible_history_without_writes(rows):
    def execute(query):
        assert query.startswith("SELECT ")
        return SimpleNamespace(fetchall=lambda: rows)

    with pytest.raises(ValueError, match="Incompatible"):
        schema.apply(SimpleNamespace(execute=execute))


@pytest.mark.parametrize("name", ["supervisor", "backend", "catalog"])
def test_maintenance_rechecks_locks_and_stop(tmp_path, name):
    state = tmp_path / "State"
    state.mkdir()
    with (
        take_lock(name, tmp_path),
        pytest.raises(ValueError, match="both locks"),
        maintenance.exclusive(tmp_path),
    ):
        pytest.fail()
    (state / "state.json").write_text('{"state":"running"}')
    with pytest.raises(ValueError, match="stopped"), maintenance.exclusive(tmp_path):
        pytest.fail()
    (state / "state.json").write_text('{"state":"stopped"}')
    with maintenance.exclusive(tmp_path):
        assert take_lock("backend", tmp_path) is None


def test_no_stage_under_legacy_dataset(tmp_path):
    source = Storage(tmp_path / "runtime", tmp_path / "pg", tmp_path / "archive")
    (source.runtime / "Config").mkdir(parents=True)
    (source.runtime / "Config/settings.json").write_text(json.dumps({"roots": source.settings()}))
    with pytest.raises(ValueError, match="separate"):
        source_storage(
            source.runtime, Storage(tmp_path / "new", source.datasets / "nested", tmp_path / "copy")
        )
    assert not source.datasets.exists()


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime")
def test_resume_after_history_write_failure(tmp_path, monkeypatch):
    runtime = tmp_path / "Runtime"
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    try:
        version = manage("init")
        data = tmp_path / "Datasets/Published" / version / "sample.parquet"
        published = data.stat()
        with maintenance.administrator() as db:
            db.execute("CREATE TABLE exposure_history (id int PRIMARY KEY)")
            db.execute("INSERT INTO exposure_history VALUES (1)")
            db.execute("DROP TABLE exposure_events, exposure_checkpoints, market_versions")
            db.execute("DELETE FROM schema_history WHERE version >= 2")
            db.execute("ALTER TABLE diagnostics DROP COLUMN provider_id")
            db.execute("ALTER TABLE schema_history ADD CONSTRAINT interrupt CHECK (version<2)")
            with pytest.raises(psycopg.errors.CheckViolation):
                maintenance.upgrade()
            assert schema.version(db) == 1
            with pytest.raises(psycopg.errors.UndefinedColumn):
                db.execute("SELECT provider_id FROM diagnostics")
            db.execute("ALTER TABLE schema_history DROP CONSTRAINT interrupt")
            with monkeypatch.context() as failed:

                def unavailable(*args, **kwargs):
                    raise OSError("Cannot decode backup")

                failed.setattr(maintenance, "backup", unavailable)
                with pytest.raises(OSError, match="decode"):
                    maintenance.upgrade()
            assert schema.version(db) == 1
            manage("upgrade")
            applied = db.execute("SELECT xmin,* FROM schema_history ORDER BY version").fetchall()
            assert schema.version(db, current=True) == len(schema.STEPS)
            manage("upgrade")
            assert (
                db.execute("SELECT xmin,* FROM schema_history ORDER BY version").fetchall()
                == applied
            )
            assert db.execute("SELECT * FROM exposure_history").fetchall() == [(1,)]
            assert (
                data.stat().st_ino == published.st_ino
                and data.stat().st_mtime_ns == published.st_mtime_ns
            )
            future = len(schema.STEPS) + 1
            db.execute("INSERT INTO schema_history VALUES (%s,'future')", (future,))
            assert "Incompatible" in manage("upgrade", error=True)
            with pytest.raises(ValueError, match="Incompatible"):
                connection()
            assert db.execute(
                "SELECT digest FROM schema_history WHERE version=%s", (future,)
            ).fetchone() == ("future",)
        dumps = list((runtime / "State").glob("pre-upgrade-*.dump"))
        assert len(dumps) == 2
        for dump in dumps:
            assert (
                dump.with_suffix(".sha256").read_text()
                == hashlib.sha256(dump.read_bytes()).hexdigest()
            )
    finally:
        cleanup(runtime, DB)


@pytest.mark.parametrize(
    "changes",
    [
        {"transition": {"kind": "backend_failed"}},
        {"pending_transitions": [{}]},
        {"pending_transitions": [{}] * 33},
        {"pending_transitions": "invalid"},
    ],
)
def test_invalid_replay_state_cannot_be_erased(tmp_path, changes):
    from backend.adapters.snapshot import stopped_state

    (tmp_path / "State").mkdir()
    (tmp_path / "State/state.json").write_text(json.dumps({"state": "stopped", **changes}))
    with pytest.raises(ValueError):
        stopped_state(tmp_path)


def test_conflicting_pending_submissions_and_unrecognized_fields(tmp_path):
    from backend.adapters.snapshot import request_status

    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: None))
    record = {
        "submission_id": "00000000-0000-0000-0000-000000000001",
        "executor": "cpu",
        "dataset": "a" * 64,
    }
    versions = {record["dataset"]}
    path = tmp_path / "request-original.json"
    path.write_text(json.dumps(record))
    seen = {}
    assert request_status(db, path, versions, seen) == "pending"
    other = tmp_path / "request-second.json"
    for bad in (record | {"executor": "gpu"}, record | {"extra": "unrecognized"}):
        other.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            request_status(db, other, versions, seen)
    other.write_text(json.dumps(record)[:-1] + ',"executor":"cpu"}')
    with pytest.raises(ValueError):
        request_status(db, other, versions, seen)
