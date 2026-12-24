"""Append permanent metadata in short PostgreSQL transactions under the application role."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from uuid import UUID

import psycopg

from backend.adapters.runtime import connection
from backend.domain.errors import ExposureConflict, ExposureFailure
from backend.domain.exposure import AccessEvent, AccessHistory, Checkpoint, Period, Reason

COLUMNS = (
    "event_id, caller, instrument, start_us, end_us, dataset_version, split_revision, "
    "occurred_us, decision, reason"
)


@contextmanager
def _transaction(
    connect: Callable[[], AbstractContextManager[psycopg.Connection]] = connection,
) -> Iterator[psycopg.Connection]:
    """Bound lock waits and translate storage failures, including a lost commit reply."""
    try:
        with connect() as db, db.transaction() as transaction:
            db.execute("SET LOCAL lock_timeout = '2s'")
            db.execute("SET LOCAL synchronous_commit = on")
            if db.execute("SHOW fsync").fetchone() != ("on",):
                raise ExposureFailure("Database durability is disabled")
            yield db
        # A disconnect before COMMIT can leave the context normally without a commit.
        if transaction.status is not psycopg.Transaction.Status.COMMITTED:
            raise ExposureFailure("Unconfirmed local exposure transaction")
    except (psycopg.Error, OSError, KeyError, ValueError, TypeError) as exc:
        raise ExposureFailure("Local exposure history unavailable") from exc


def _event(row: tuple) -> AccessEvent:
    """Reject malformed rows and inconsistent decision fields during recovery."""
    key, caller, pair, start, end, version, split, at, decision, reason = row
    event = AccessEvent(key, caller, pair, Period(start, end), version, split, at, Reason(reason))
    if event.reason.decision != decision:
        raise ExposureFailure("Inconsistent exposure decision")
    return event


def _append(db: psycopg.Connection, event: AccessEvent) -> None:
    """Insert once and compare the complete conflicting row under READ COMMITTED."""
    cursor = db.execute(
        f"INSERT INTO exposure_events ({COLUMNS}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (event_id) DO NOTHING",
        (
            event.event_id,
            event.caller,
            event.instrument,
            event.period.start_us,
            event.period.end_us,
            event.version,
            event.split_revision,
            event.occurred_us,
            event.reason.decision,
            event.reason.value,
        ),
    )
    if not cursor.rowcount:
        row = db.execute(
            f"SELECT {COLUMNS} FROM exposure_events WHERE event_id=%s", (event.event_id,)
        ).fetchone()
        if not row or _event(row) != event:
            raise ExposureConflict("Exposure event identity conflict")


def observed_us(key: UUID) -> int | None:
    """Recover the original timestamp for an evicted refusal without probing the mirror."""
    with _transaction() as db:
        row = db.execute(
            "SELECT occurred_us FROM exposure_events WHERE event_id=%s", (key,)
        ).fetchone()
        return row[0] if row else None


def append(event: AccessEvent, *, connect=connection) -> None:
    """Commit the event or raise ExposureFailure. The original identity is safe to retry."""
    with _transaction(connect) as db:
        _append(db, event)


def snapshot(*, connect=connection) -> AccessHistory:
    """Read the last verified mirror prefix and the local log from one database view."""
    with _transaction(connect) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        row = db.execute(
            "SELECT sequence,digest FROM exposure_checkpoints ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        events = db.execute(f"SELECT {COLUMNS} FROM exposure_events ORDER BY event_id")
        return AccessHistory(tuple(_event(r) for r in events), Checkpoint(*row) if row else None)


def accept(history: AccessHistory, *, connect=connection) -> None:
    """Commit recovered events and their prefix together, never advancing past a conflict."""
    with _transaction(connect) as db:
        for event in history.events:
            _append(db, event)
        if marker := history.checkpoint:
            db.execute(
                "INSERT INTO exposure_checkpoints VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (marker.sequence, marker.digest),
            )
            if db.execute(
                "SELECT digest FROM exposure_checkpoints WHERE sequence=%s", (marker.sequence,)
            ).fetchone() != (marker.digest,):
                raise ExposureFailure("Exposure checkpoint conflict")
