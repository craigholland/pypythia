"""Export only the reviewed schema as typed data. Never execute SQL supplied by a backup."""

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

import psycopg

from backend.adapters import exposure, maintenance, runtime, schema, snapshot
from backend.domain.exposure import AccessEvent, AccessHistory

# Binary COPY preserves bytea, signed integers, timestamptz and UUIDs. Reinstall
# schema history from the reviewed build instead of trusting archived DDL.
_TABLES = {
    "diagnostics": (snapshot.COLUMNS, "submission_id"),
    "exposure_events": (exposure.COLUMNS, "event_id"),
    "exposure_checkpoints": ("sequence,digest", "sequence"),
    "market_versions": ("version,instrument,revision,manifest", "version"),
}


@contextmanager
def locked():
    """Hold all persistent application tables against changes for one stopped snapshot."""
    with maintenance.administrator() as db, db.transaction() as transaction:
        db.execute(
            "LOCK TABLE diagnostics, exposure_events, exposure_checkpoints, market_versions, schema_history "
            "IN SHARE MODE NOWAIT"
        )
        schema.version(db, current=True)
        tables = db.execute(
            "SELECT schemaname,tablename FROM pg_tables WHERE schemaname "
            "NOT IN ('pg_catalog','information_schema')"
        ).fetchall()
        if set(tables) != {("public", name) for name in (*_TABLES, "schema_history")}:
            raise ValueError("Unsupported database contents. Preserve all tables.")
        for table, (projection, _) in _TABLES.items():
            actual = db.execute(f"SELECT * FROM {table} LIMIT 0").description
            if not actual or {col.name for col in actual} != set(
                projection.replace(" ", "").split(",")
            ):
                raise ValueError("Unsupported database columns. Preserve the source.")
        yield db
    if transaction.status is not psycopg.Transaction.Status.COMMITTED:
        raise ValueError("Snapshot transaction was interrupted")


def export(db, folder: Path | None = None) -> dict[str, str]:
    """Stream each table in identity order, optionally saving the exact bytes to a fresh set."""
    result = {}
    for name, (columns, key) in _TABLES.items():
        digest = hashlib.sha256()
        sql = f"COPY (SELECT {columns} FROM {name} ORDER BY {key}) TO STDOUT (FORMAT BINARY)"
        path = folder / f"{name}.bin" if folder else None
        with (
            db.cursor().copy(sql) as rows,
            path.open("xb") if path else open(os.devnull, "wb") as output,
        ):
            for block in rows:
                digest.update(block)
                output.write(block)
            if path:
                output.flush()
                os.fsync(output.fileno())
        result[f"Tables/{name}.bin"] = digest.hexdigest()
    return result


def populate(db, folder: Path, expected: dict[str, str]) -> None:
    """Insert into a fresh database only and compare the round-tripped binary streams."""
    schema.version(db, current=True)
    for name, (columns, _) in _TABLES.items():
        with (
            (folder / f"{name}.bin").open("rb") as source,
            db.cursor().copy(f"COPY {name} ({columns}) FROM STDIN (FORMAT BINARY)") as rows,
        ):
            while block := source.read(1024 * 1024):
                rows.write(block)
    if export(db) != expected:
        raise ValueError("Restored database does not match its backup")


def require_disabled(db) -> None:
    """Allow administrative replay only while the staged application cannot log in."""
    if runtime.read("settings.json")["phase"] != "building" or db.execute(
        "SELECT rolcanlogin FROM pg_roles WHERE rolname='pythia_app'"
    ).fetchone() != (False,):
        raise ValueError("Restore requires a disabled target")


@contextmanager
def _disabled():
    """Verify the target and its application fence before opening a replay transaction."""
    with maintenance.administrator() as db:
        require_disabled(db)
        yield db


class RecoveryStore:
    """Use the normal exposure transactions without enabling the application login."""

    def append(self, event: AccessEvent) -> None:
        """Preserve an event using the installed local format."""
        exposure.append(event, connect=_disabled)

    def snapshot(self) -> AccessHistory:
        """Read the restored prefix while applications are fenced."""
        return exposure.snapshot(connect=_disabled)

    def accept(self, history: AccessHistory) -> None:
        """Commit recovered events and their verified prefix as one transaction."""
        exposure.accept(history, connect=_disabled)
