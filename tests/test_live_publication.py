"""Verify the PostgreSQL commit point and include market versions in stopped recovery."""

import json
import os
import stat
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from test_live import cleanup
from test_live_backup import media as media
from test_live_backup import select
from test_live_storage import DB, manage
from test_market_publication import CALENDAR, PLAN, sources

from backend import backup
from backend.adapters import exposure, maintenance, market_catalog, runtime
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.paths import Storage
from backend.domain.exposure import AccessEvent, Period, Reason
from backend.exposure import maintain
from backend.market_publication import publish
from backend.research_engine.exposure import Exposure, Recorded

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable PostgreSQL")


def catalog():
    with runtime.connection() as db:
        return dict(
            db.execute("SELECT version,manifest FROM market_versions ORDER BY version").fetchall()
        )


def test_catalog_visibility_and_restore(media, tmp_path, monkeypatch):
    source = tmp_path / "source" / "Runtime"
    inputs = sources(tmp_path)
    failed = []
    insert = market_catalog._insert
    register = market_catalog.register

    def interrupted(db, version, raw):
        insert(db, version, raw)
        assert version not in catalog()
        failed.append(version)
        raise TimeoutError("before commit")

    def lost(*args):
        failed.append(register(*args))
        raise TimeoutError("after commit")

    try:
        diagnostic = manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        storage = Storage.configured(cfg)
        service = Exposure(exposure, Mirror.enrolled(cfg, storage))
        observed = AccessEvent(
            uuid4(), "test", "EURUSD", Period(1, 100), "older", "prior", 1000, Reason.EVALUATION
        )
        assert service.record(observed) == Recorded.OPENED
        with monkeypatch.context() as fault:
            fault.setattr(market_catalog, "_insert", interrupted)
            with pytest.raises(TimeoutError, match="before"):
                publish(PLAN, CALENDAR, inputs)
        assert catalog() == {}
        first = publish(PLAN, CALENDAR, inputs)
        assert failed == [first] and first in catalog()
        original = catalog()
        changed = replace(PLAN, revision="another-approved-split")
        with monkeypatch.context() as fault:
            fault.setattr(market_catalog, "register", lost)
            with pytest.raises(TimeoutError, match="after"):
                publish(changed, CALENDAR, inputs)
        second = failed[-1]
        assert first != second and set(catalog()) == {first, second}
        assert publish(changed, CALENDAR, inputs) == second
        assert publish(PLAN, CALENDAR, inputs) == first
        saved = catalog()
        assert saved[first] == original[first]
        assert runtime.read("active.json") == {"version": diagnostic}
        assert exposure.snapshot().events == (observed,)
        with runtime.connection() as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("DELETE FROM market_versions")
        with runtime.connection() as db:
            files = market_catalog.inventory(db, storage.datasets)
            expected = {p.relative_to(storage.datasets): digest for p, digest in files.items()}
        assert len(files) > 4
        snapshot = backup.backup()
    finally:
        cleanup(source, DB)
    assert source.parent.resolve().parent == tmp_path.resolve()
    source.parent.rename(tmp_path / "unavailable")
    target = tmp_path / "recovered" / "Runtime"
    select(monkeypatch, target)
    try:
        backup.restore(media, snapshot, (Period(101, 120),))
        assert catalog() == saved and observed in exposure.snapshot().events
        recovered = Storage.configured(runtime.read("settings.json"))
        with runtime.connection() as db:
            files = market_catalog.inventory(db, recovered.datasets)
            assert {
                p.relative_to(recovered.datasets): digest for p, digest in files.items()
            } == expected
        assert runtime.read("active.json") == {"version": diagnostic}
        assert publish(PLAN, CALENDAR, inputs) == first
        assert catalog() == saved
    finally:
        cleanup(target, DB)


def test_catalog_loss_after_reconciliation_keeps_login_disabled(media, tmp_path, monkeypatch):
    source = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        version = publish(PLAN, CALENDAR, sources(tmp_path))
        snapshot = backup.backup()
    finally:
        cleanup(source, DB)
    target = tmp_path / "staged" / "Runtime"
    select(monkeypatch, target)
    enable = backup._enable

    def lose_version(*args):
        with maintenance.administrator() as db:
            assert (
                db.execute("DELETE FROM market_versions WHERE version=%s", (version,)).rowcount == 1
            )
        enable(*args)

    monkeypatch.setattr(backup, "_enable", lose_version)
    try:
        with pytest.raises(ValueError, match="Market catalog changed"):
            backup.restore(media, snapshot, (Period(101, 120),))
        assert runtime.read("settings.json")["phase"] == "building"
        assert not (target.parent / "PostgreSQL" / "Data" / "postmaster.pid").exists()
        manage("start")
        with maintenance.administrator() as db:
            backup.tables.require_disabled(db)
    finally:
        cleanup(target, DB)


def test_changed_bytes_never_register_or_overwrite_existing_versions(media, tmp_path, monkeypatch):
    inputs = sources(tmp_path)
    register = market_catalog.register

    def corrupt_then_register(root, stage, raw):
        file = json.loads(raw)["files"][0]
        path = stage / file["period_id"] / file["name"]
        path.chmod(stat.S_IWRITE)
        path.write_bytes(b"damaged")
        return register(root, stage, raw)

    try:
        manage("init")
        maintain(media)
        version = publish(PLAN, CALENDAR, inputs)
        original = catalog()
        with monkeypatch.context() as fault:
            fault.setattr(market_catalog, "register", corrupt_then_register)
            with pytest.raises(ValueError, match="Changed market"):
                publish(replace(PLAN, price_scale=6), CALENDAR, inputs)
        assert catalog() == original
        storage = Storage.configured(runtime.read("settings.json"))
        path = storage.datasets / "Markets" / version / "development" / "ticks-202401.parquet"
        path.chmod(stat.S_IWRITE)
        path.write_bytes(b"damaged")
        with pytest.raises(ValueError, match="Changed market"):
            publish(PLAN, CALENDAR, inputs)
        with pytest.raises(ValueError, match="Changed market"):
            backup.backup()
        assert catalog() == original and path.read_bytes() == b"damaged"
    finally:
        cleanup(tmp_path / "source" / "Runtime", DB)
