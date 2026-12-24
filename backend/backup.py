"""Compose stopped, same-profile backups and fenced recovery of a synthetic installation."""

import os
import re
import time
from dataclasses import asdict
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import psycopg

from backend.adapters import backup_files as files
from backend.adapters import backup_tables as tables
from backend.adapters import exposure, maintenance, market_catalog, runtime, schema, snapshot
from backend.adapters.database import RecoveryNote, protect, provision, stop_failed
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.exposure_volume import independent
from backend.adapters.paths import Storage, runtime_root
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import AccessEvent, AccessHistory, Checkpoint, Period, Reason
from backend.research_engine.exposure import Exposure


def _mirror(settings: dict, storage: Storage) -> Mirror:
    """Always use the existing independent stream outside the snapshot tree."""
    if "exposure_mirror" not in settings:
        raise ExposureFailure("Enroll the independent exposure record before backup")
    return Mirror.enrolled(settings, storage)


def backup() -> str:
    """Publish a unique set only after a consistent read and full verification.

    Returns:
        The backup UUID in hexadecimal. Interrupted sets remain unpublished.
    """
    with maintenance.exclusive(runtime_root()):
        settings = runtime.read("settings.json")
        runtime.require_active(settings)
        storage = Storage.configured(settings)
        mirror = _mirror(settings, storage)
        checkpoint = Exposure(exposure, mirror).reconcile().checkpoint
        if checkpoint is None:
            raise ExposureFailure("No verified independent checkpoint")
        parent = mirror.root / "Sets"
        parent.mkdir(exist_ok=True)
        files.ordinary(parent, directory=True)
        identity = uuid4().hex
        folder = parent / (".partial-" + identity)
        folder.mkdir()
        protect(folder)
        (folder / "Tables").mkdir()
        with tables.locked() as db:
            before = snapshot.inventory(storage, db)
            credentials = files.credentials(storage.runtime)
            record = {
                "id": identity,
                "created_us": time.time_ns() // 1000,
                "source_data": str(storage.data),
                "schema": [list(row) for row in schema.history()],
                "settings": snapshot.preferences(settings),
                "credentials": credentials,
                "inventory": before,
                "checkpoint": asdict(checkpoint),
                "tables": tables.export(db, folder / "Tables"),
                "files": files.capture(
                    storage, folder, market_catalog.inventory(db, storage.datasets)
                ),
            }
            if (
                runtime.read("settings.json") != settings
                or files.credentials(storage.runtime) != credentials
                or snapshot.inventory(storage, db) != before
                or exposure.snapshot().checkpoint != checkpoint
            ):
                raise ValueError("Installation changed during backup")
            files.seal(folder, record)
            if files.verified(folder, identity) != record:
                raise ValueError("Backup verification failed")
        folder.rename(parent / identity)
        return identity


def _targets(postgresql: Path | None, datasets: Path | None) -> Storage:
    """Validate all three roots before creating any one of them."""
    root = runtime_root()
    requested = (
        Path(os.environ["PYPYTHIA_RUNTIME"])
        if os.getenv("PYPYTHIA_RUNTIME")
        else Path(os.environ["PYPYTHIA_HOME"]) / "Runtime"
    )
    if requested != root:
        raise ValueError("Use the direct runtime path")
    target = Storage(
        root, postgresql or root.parent / "PostgreSQL", datasets or root.parent / "Datasets"
    )
    target.validate()
    for path in target.directories():
        if os.path.lexists(path):
            files.ordinary(path, directory=True)
            if any(path.iterdir()):
                raise ValueError("Restore requires empty storage roots")
    return target


def _existing(path: Path) -> Path:
    """Resolve the destination volume before creating missing directories."""
    return next(parent for parent in (path, *path.parents) if parent.is_dir())


def _load(root: Path, identity: str, target: Storage) -> dict:
    """Check independent media and the complete protected set before provisioning."""
    if not re.fullmatch("[0-9a-f]{32}", identity):
        raise ValueError("Expected a backup ID")
    volume = independent(root, Storage(*(_existing(p) for p in target.directories())))
    files.ordinary(root / "Sets", directory=True)
    record = files.verified(root / "Sets" / identity, identity)
    if (Path(record["source_data"]) / "postmaster.pid").exists():
        raise ValueError("Isolate the original PostgreSQL installation before restoring")
    mirror = _mirror(record["settings"], target)
    if (
        mirror.root != root
        or mirror.volume != volume
        or record["schema"] != [list(row) for row in schema.history()]
    ):
        raise ValueError("Wrong backup location or incompatible schema")
    return record


def _check_markets(db, target: Storage, record: dict) -> None:
    """Match every registered version and its manifest to the sealed backup.

    The manifest hash binds each catalog key, instrument and split revision.
    Checking surviving rows alone would allow a lost version to go unnoticed.
    """
    current = market_catalog.inventory(db, target.datasets)
    registered = {
        "Datasets/" + path.relative_to(target.datasets).as_posix(): digest
        for path, digest in current.items()
    }
    expected = {
        key: digest
        for key, digest in record["files"].items()
        if key.startswith("Datasets/Markets/")
    }
    if registered != expected:
        raise ValueError("Market catalog changed during recovery")


def _import(folder: Path, record: dict, target: Storage) -> None:
    """Verify restored files and request ownership against the exact restored ledger."""
    files.install(folder, record, target)
    runtime.write("state.json", record["inventory"]["state"])
    with maintenance.administrator() as db, db.transaction() as tx:
        tables.require_disabled(db)
        tables.populate(db, folder / "Tables", record["tables"])
        _check_markets(db, target, record)
        if (
            snapshot.inventory(target, db) != record["inventory"]
            or files.credentials(target.runtime) != record["credentials"]
            or snapshot.preferences(runtime.read("settings.json")) != record["settings"]
        ):
            raise ValueError("Restored installation mismatch")
    if tx.status is not psycopg.Transaction.Status.COMMITTED:
        raise ValueError("Database restore interrupted")


def _uncertain(record: dict, periods: tuple[Period, ...]) -> tuple[AccessEvent, ...]:
    """Bind the same conservative observations to retries of this snapshot and interval."""
    return tuple(
        AccessEvent(
            uuid5(UUID(record["id"]), f"uncertain/{period.start_us}/{period.end_us}"),
            "restore",
            "EURGBP",
            period,
            record["id"],
            "unknown",
            record["created_us"],
            Reason.UNCERTAIN,
        )
        for period in periods
    )


def _enable(target: Storage, staged: dict, record: dict, merged: AccessHistory) -> None:
    """Recheck all durable state after slow independent I/O and enable only that exact target."""
    if runtime.read("settings.json") != staged:
        raise ValueError("Staged settings changed during recovery")
    enabling = False
    active = staged | {"phase": "active"}
    try:
        with tables.locked() as db:
            tables.require_disabled(db)
            latest = tables.RecoveryStore().snapshot()
            _check_markets(db, target, record)
            if (
                snapshot.inventory(target, db) != record["inventory"]
                or latest.checkpoint != merged.checkpoint
                or set(latest.events) != set(merged.events)
                or runtime.read("state.json") != record["inventory"]["state"]
                or files.credentials(target.runtime) != record["credentials"]
                or runtime.read("settings.json") != staged
            ):
                raise ValueError("Staged installation changed during recovery")
            enabling = True
            db.execute("ALTER ROLE pythia_app LOGIN")
        runtime.write("settings.json", active)
    except BaseException as error:
        # Either operation can succeed before its acknowledgment is lost.
        if enabling:
            try:
                with maintenance.administrator() as db:
                    db.execute("ALTER ROLE pythia_app NOLOGIN")
            except Exception:
                error.add_note(RecoveryNote.LOGIN)
            try:
                if runtime.read("settings.json") == active:
                    runtime.write("settings.json", staged)
            except Exception:
                error.add_note(RecoveryNote.PHASE)
        raise


def restore(
    root: Path,
    identity: str,
    periods: tuple[Period, ...],
    postgresql: Path | None = None,
    datasets: Path | None = None,
) -> dict:
    """Restore without the original database. Never start, dispatch or infer non-exposure.

    Args:
        root: Enrolled backup parent containing Sets and Exposure.
        identity: Published set UUID, without a path.
        periods: Every potentially affected UTC interval since this snapshot.
        postgresql: Optional empty, remapped cluster root.
        datasets: Optional empty, remapped archive root.

    Returns:
        Counts of requests classified against the ledger, without retrying pending work.

    Raises:
        ExposureFailure: Leave the incomplete target disabled. Preserve it for diagnosis
            and retry the same set and intervals into fresh roots.
    """
    if not periods:
        raise ValueError("Supply all potentially affected UTC intervals")
    target = _targets(postgresql, datasets)
    record = _load(root, identity, target)
    uncertain = _uncertain(record, periods)
    staged = provision(target, record["settings"], restored=files.unpack(record))
    try:
        with maintenance.exclusive(target.runtime):
            _import(root / "Sets" / identity, record, target)
            local = tables.RecoveryStore()
            if local.snapshot().checkpoint != Checkpoint(**record["checkpoint"]):
                raise ExposureFailure("Restored checkpoint differs from backup")
            service = Exposure(local, _mirror(record["settings"], target))
            merged = service.restore(uncertain, survivor=None)
            _enable(target, staged, record, merged)
    except BaseException as error:
        stop_failed(target, staged, error)
        raise
    states = list(record["inventory"]["requests"].values())
    return {key: states.count(key) for key in ("pending", "committed")}
