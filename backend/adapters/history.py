"""Read a bounded snapshot without creating or repairing any runtime files."""

import sqlite3
from collections.abc import Callable
from contextlib import closing

from backend.adapters.journal import Journal, Position
from backend.domain.errors import CursorAhead, HistoryUnavailable
from backend.domain.history import Cursor, EventPage, FeedStatus, Transition


def _event(row: tuple) -> tuple[int, Transition]:
    """Revalidate persisted context against the writer's allowlist before delivery."""
    sequence, identity, at, launch, component, severity, kind, worker = row
    event = Transition(identity, at, launch, kind, worker)
    if (component, severity) != event.CODES[kind]:
        raise ValueError("Invalid transition codes")
    return sequence, event


class Reader:
    """Serve retained events while keeping health independent of SQLite and writer locks."""

    def __init__(self, journal: Journal, incomplete: Callable[[], bool]):
        """Share availability and include the writer's warning when even State is unwritable."""
        self.journal = journal
        self.incomplete = incomplete

    def status(self) -> FeedStatus:
        """Combine the latest I/O outcome with the independent sticky warning."""
        available = self.journal.available.is_set()
        try:
            self.journal.warning.stat()
        except FileNotFoundError:
            return FeedStatus(available, not available or self.incomplete())
        except OSError:
            pass
        return FeedStatus(available, True)

    def read(self, limit: int, after: Cursor | None) -> EventPage:
        """Read one page and look ahead by one row in the same short transaction.

        Raises:
            CursorAhead: The sequence exceeds the high-water mark for this generation.
            HistoryUnavailable: Missing, busy, corrupt or inconsistent journal.
        """
        if not 1 <= limit <= 256:
            raise ValueError("Invalid page size")
        try:
            uri = self.journal.path.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.025, isolation_level=None)) as db:
                db.execute("BEGIN")
                start = Position.resume(
                    db, after.generation if after else None, after.sequence if after else 0
                )
                rows = db.execute(
                    """SELECT sequence,event_id,occurred_at_unix_ms,launch,
                              component,severity,kind,worker_type
                       FROM events WHERE sequence > ? ORDER BY sequence LIMIT ?""",
                    (start.sequence, limit + 1),
                ).fetchall()
                # Include lookahead. Only the retention range can explain a hole.
                previous = start.sequence
                for sequence, *_ in rows:
                    if sequence <= previous or sequence > max(previous, start.expired_through) + 1:
                        raise sqlite3.DatabaseError("Inconsistent journal sequence")
                    previous = sequence
            events = tuple(_event(row) for row in rows[:limit])
        except CursorAhead:
            raise
        except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError) as exc:
            self.journal.available.clear()
            raise HistoryUnavailable("History unavailable") from exc
        self.journal.available.set()
        next_cursor = Cursor(start.generation, events[-1][0] if events else start.sequence)
        gap = start.gap or ("incomplete" if self.status().history_incomplete else "")
        return EventPage(events, next_cursor, len(rows) > limit, gap)
