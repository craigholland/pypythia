"""Stage a disposable 0.3.0 installation beside its source, then choose exactly one writer."""

from contextlib import contextmanager
from pathlib import Path

from backend.adapters import schema, snapshot
from backend.adapters.database import provision, stop_failed
from backend.adapters.maintenance import administrator, exclusive, load
from backend.adapters.paths import Storage, runtime_root
from backend.adapters.runtime import read, write


def source_storage(root: Path, target: Storage):
    """Reject nested roots on either side before creating any destination directories."""
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("Use the absolute source runtime path")
    cfg = load(root / "Config/settings.json")
    source = Storage.configured(cfg, root)
    for old in source.directories():
        for new in target.directories():
            if old.is_relative_to(new) or new.is_relative_to(old):
                raise ValueError("Source and destination storage must be separate")
    return source


@contextmanager
def original(source: Storage):
    """Exclude launches and ledger writes and refuse any unrecognized persistent tables."""
    with (
        administrator(source.runtime, legacy=True) as db,
        db.transaction(),
    ):
        cfg = load(source.runtime / "Config/settings.json")
        if Storage.configured(cfg, source.runtime) != source:
            raise ValueError("Source storage changed")
        tables = db.execute(
            "SELECT schemaname,tablename FROM pg_tables WHERE schemaname NOT IN "
            "('pg_catalog','information_schema')"
        ).fetchall()
        if tables != [("public", "diagnostics")]:
            raise ValueError(
                "Expected only the 0.3.0 diagnostics table. Preserve all other history."
            )
        if db.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia'").fetchone() != (
            True,
        ):
            raise ValueError("Source already fenced. Inspect cutover before continuing.")
        db.execute("LOCK TABLE diagnostics IN SHARE MODE NOWAIT")
        columns = db.execute("SELECT * FROM diagnostics LIMIT 0").description
        if not columns or {c.name for c in columns} != set(snapshot.COLUMNS.split(",")):
            raise ValueError("Unexpected receipt columns. Preserve the source for inspection.")
        yield cfg, db


def verify(target, db, expected, preferences):
    """Accept only a complete, matching installation that has never admitted a writer."""
    schema.version(db, current=True)
    if db.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia_app'").fetchone() != (
        False,
    ):
        raise ValueError("Target already enabled")
    if (
        snapshot.preferences(read("settings.json")) != preferences
        or snapshot.inventory(target, db) != expected
    ):
        raise ValueError("Staged installation changed or incomplete")


def stage(root: Path, target: Storage):
    """Build a fresh disabled cluster, stream receipts and validate the complete stopped copy."""
    source = source_storage(root, target)
    with exclusive(source.runtime), original(source) as (settings, old):
        preferences = snapshot.preferences(settings)
        configured = provision(target, preferences)
        try:
            with exclusive(target.runtime), administrator() as db, db.transaction():
                expected = snapshot.inventory(source, old, target)
                snapshot.copy_rows(old, db)
                write("state.json", expected["state"])
                verify(target, db, expected, preferences)
                staged = read("settings.json") | {"phase": "staged"}
                write(
                    "migration.json",
                    {
                        "source": str(root),
                        "cluster": settings["cluster_id"],
                        "snapshot": expected,
                        "installation": snapshot.installation_digest(target, staged),
                    },
                )
            write("settings.json", staged)
        except BaseException as error:
            stop_failed(target, configured, error)
            raise
    print("Staged with login disabled. Inspect migration.json and choose cutover or rollback.")


def decide(*, rollback: bool):
    """Fence the old writer before activating the new one. Never rewind an enabled installation."""
    with exclusive(runtime_root()), administrator() as db:
        settings = read("settings.json")
        if settings.get("phase") != "staged":
            raise ValueError("Only an unactivated staged installation can change writers")
        target = Storage.configured(settings)
        record = read("migration.json")
        source = source_storage(Path(record["source"]), target)
        with exclusive(source.runtime):
            complete(source, target, settings, record, db, rollback)


def complete(source, target, settings, record, db, rollback):
    """Keep both installations locked until the old login is fenced and the new one enabled."""
    with original(source) as (cfg, old):
        if record["cluster"] != cfg["cluster_id"]:
            raise ValueError("Source cluster changed")
        if rollback:
            write("settings.json", settings | {"phase": "retired"})
            print("Staged copy retired. Keep the original runtime selected.")
            return
        expected = record["snapshot"]
        if snapshot.inventory(source, old) != expected:
            raise ValueError("Source changed. Roll back the stage and take a fresh snapshot.")
        if (
            snapshot.installation_digest(target, settings) != record["installation"]
            or read("state.json") != expected["state"]
        ):
            raise ValueError("Staged configuration, credentials or replay state changed")
        verify(target, db, expected, snapshot.preferences(cfg))
        # A crash from here on needs forward recovery. Never auto-reenable the source.
        write("settings.json", settings | {"phase": "switching"})
        old.execute("ALTER ROLE pythia NOLOGIN")
    with administrator(source.runtime, legacy=True) as check:
        if (
            check.execute(
                "SELECT 1 FROM pg_stat_activity WHERE usename='pythia' "
                "UNION ALL SELECT 1 FROM pg_roles WHERE rolname='pythia' AND rolcanlogin"
            ).fetchone()
            or snapshot.inventory(source, check) != expected
        ):
            raise ValueError("Source still in use or changed. Inspect cutover before recovery.")
    db.execute("ALTER ROLE pythia_app LOGIN")
    write("settings.json", settings | {"phase": "active"})
    print("Source login disabled. New installation active and stopped.")
