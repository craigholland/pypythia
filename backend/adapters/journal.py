"""Protected local operational history, independent of the research database."""

import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from typing import ClassVar

from backend.adapters.paths import control
from backend.domain.diagnostic import WORKER_KEY

RETENTION_MS = 90 * 86400 * 1000


@dataclass(frozen=True)
class Transition:
    """A single observation. Reuse this record verbatim when retrying a write."""

    event_id: str
    occurred_at_unix_ms: int
    launch: str
    kind: str
    worker_type: str = ""

    # Fixed codes only. Process output and exception details belong in local logs.
    CODES: ClassVar[dict[str, tuple[str, str]]] = {
        "backend_started": ("supervisor", "info"),
        "backend_recovering": ("supervisor", "warning"),
        "backend_stopped": ("supervisor", "info"),
        "backend_failed": ("supervisor", "error"),
        "worker_lost": ("worker", "warning"),
        "worker_recovered": ("worker", "info"),
        "worker_unavailable": ("worker", "warning"),
        "provider_ready": ("provider", "info"),
        "provider_lost": ("provider", "warning"),
        "provider_unavailable": ("provider", "error"),
        "history_gap": ("journal", "warning"),
    }

    def __post_init__(self):
        """Reject unsafe context before accepting the record for persistence."""
        if not re.fullmatch("[0-9a-f]{32}", self.event_id) or self.kind not in self.CODES:
            raise ValueError("Invalid event identity or kind")
        if not isinstance(self.launch, str) or (
            self.launch and not re.fullmatch("[0-9a-f]{32}", self.launch)
        ):
            raise ValueError("Invalid launch identity")
        if type(self.occurred_at_unix_ms) is not int or not 0 < self.occurred_at_unix_ms < 2**63:
            raise ValueError("Invalid UTC timestamp")
        if self.CODES[self.kind][0] == "worker":
            if not WORKER_KEY.fullmatch(self.worker_type):
                raise ValueError("Invalid worker key")
        elif self.worker_type != "":
            raise ValueError("Unexpected worker context")


@dataclass(frozen=True)
class Position:
    """A cursor rebased against the generation and retention floor in one read transaction."""

    generation: str
    sequence: int
    gap: str = ""

    @classmethod
    def resume(cls, db: sqlite3.Connection, generation: str, sequence: int) -> Position:
        """Check replacement before comparing numbers belonging to different generations."""
        current, high, floor, expired = db.execute(
            "SELECT generation,high,floor,expired_through FROM history"
        ).fetchone()
        if generation != current:
            return cls(current, floor, "replaced")
        if sequence < 0 or sequence > high:
            raise ValueError("Cursor outside journal range")
        if sequence < expired:
            # Concurrent producers can commit in a different order from observation.
            # Warn about holes without skipping retained entries before the last hole.
            return cls(current, max(sequence, floor), "expired")
        return cls(current, sequence)


class Journal:
    """Serialize short transactions on a writer thread outside runtime locks."""

    def __init__(self):
        """Resolve paths under protected State without opening the journal."""
        self.path: Path = control("events.sqlite3")
        self.warning = control("history-incomplete")

    def replace_damaged(self, archive: Callable[[], None]) -> Path:
        """Replace only proven corruption under both runtime locks, keeping the original bytes."""
        # Never classify a permissions error, hot rollback journal or lock as corruption.
        if any(Path(str(self.path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
            raise ValueError("SQLite sidecars present. Inspect the stopped journal before repair.")
        try:
            with closing(
                sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.025)
            ) as db:
                if db.execute("PRAGMA quick_check").fetchall() == [("ok",)]:
                    raise ValueError("Journal is healthy. Replacement refused.")
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 not in (
                sqlite3.SQLITE_CORRUPT,
                sqlite3.SQLITE_NOTADB,
            ):
                raise ValueError("Journal damage unconfirmed. Replacement refused.") from exc

        self.mark_incomplete()
        gap = observed("history_gap", "")
        backup = self.path.with_suffix(f".{gap.event_id}.damaged")
        with self.path.open("rb") as source, backup.open("xb") as target:
            shutil.copyfileobj(source, target)
        candidate = Journal()
        candidate.path = backup.with_suffix(".pending")
        if not candidate.persist((gap,), gap.occurred_at_unix_ms):
            raise ValueError("Cannot initialize replacement. Original retained.")
        # Clear old-generation confirmations first. A crash before the swap
        # leaves the damaged file and warning in place for an explicit retry.
        archive()
        candidate.path.replace(self.path)
        return backup

    def _connect(self) -> sqlite3.Connection:
        """Limit writer lock waits and use explicit transactions for both writers."""
        return sqlite3.connect(self.path, timeout=0.025, isolation_level=None)

    def _initialize(self, db: sqlite3.Connection):
        """Create the journal atomically under the caller's immediate transaction."""
        db.execute("""CREATE TABLE IF NOT EXISTS history (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            generation TEXT NOT NULL, high INTEGER NOT NULL, floor INTEGER NOT NULL,
            expired_through INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            sequence INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE,
            occurred_at_unix_ms INTEGER NOT NULL, launch TEXT NOT NULL,
            component TEXT NOT NULL, severity TEXT NOT NULL,
            kind TEXT NOT NULL, worker_type TEXT NOT NULL
        )""")
        db.execute("INSERT OR IGNORE INTO history VALUES (1, ?, 0, 0, 0)", (secrets.token_hex(16),))

    def persist(
        self, transitions: tuple[Transition, ...], now_ms: int, *, expire: bool = False
    ) -> bool:
        """Append observations once and optionally expire old history.

        Call from the background writer, including periodic ticks with no events.
        Return False on contention or damage and flag the gap outside SQLite.
        Retrying a committed observation cannot consume a second sequence number.
        """
        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self._initialize(db)
                cutoff = now_ms - RETENTION_MS
                for item in transitions:
                    if item.occurred_at_unix_ms >= cutoff:
                        self._append(db, item)
                if expire:
                    db.execute(
                        """UPDATE history SET expired_through =
                        MAX(expired_through, COALESCE((SELECT MAX(sequence) FROM events
                        WHERE occurred_at_unix_ms < ?), 0))""",
                        (cutoff,),
                    )
                    db.execute("DELETE FROM events WHERE occurred_at_unix_ms < ?", (cutoff,))
                    db.execute("""UPDATE history SET floor =
                        COALESCE((SELECT MIN(sequence)-1 FROM events), high)""")
            return True
        except sqlite3.Error, OSError:
            self.mark_incomplete()
            return False

    def mark_incomplete(self) -> None:
        """Leave a warning readable without opening the affected database."""
        try:
            self.warning.touch()
        except OSError:
            # The writer also retains a warning in memory when State is inaccessible.
            pass

    @staticmethod
    def _append(db: sqlite3.Connection, item: Transition):
        """Allocate a sequence only on first delivery and reject conflicting retries."""
        component, severity = item.CODES[item.kind]
        row = (
            item.event_id,
            item.occurred_at_unix_ms,
            item.launch,
            component,
            severity,
            item.kind,
            item.worker_type,
        )
        existing = db.execute(
            """SELECT event_id,occurred_at_unix_ms,launch,component,
                              severity,kind,worker_type FROM events WHERE event_id=?""",
            (item.event_id,),
        ).fetchone()
        if existing is not None:
            if existing != row:
                raise sqlite3.IntegrityError("Conflicting transition")
            return
        db.execute("UPDATE history SET high=high+1")
        db.execute("INSERT INTO events SELECT high,?,?,?,?,?,?,? FROM history", row)


def utc_ms() -> int:
    """Read UTC at observation time, independently of scheduling deadlines."""
    return time.time_ns() // 1_000_000


def observed(kind: str, launch: str, worker_type: str = "") -> Transition:
    """Allocate one identity at observation time, before any queueing or disk access."""
    return Transition(secrets.token_hex(16), utc_ms(), launch, kind, worker_type)


class Writer:
    """Enqueue without waiting for SQLite and expire history even during idle periods."""

    def __init__(
        self, journal: Journal, *, clock: Callable[[], int] = utc_ms, interval: float = 3600
    ):
        """Start the process-local writer with a bounded backlog and hourly maintenance."""
        self.journal = journal
        self.clock = clock
        self.interval = interval
        self.pending: Queue[tuple[Transition, threading.Event] | None] = Queue(maxsize=256)
        self.incomplete = threading.Event()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="runtime-journal", daemon=True)
        self.thread.start()

    def publish(self, item: Transition) -> threading.Event:
        """Return a nonblocking acknowledgment set only after the transaction commits."""
        committed = threading.Event()
        try:
            self.pending.put_nowait((item, committed))
        except Full:
            self.incomplete.set()
        return committed

    def close(self) -> None:
        """Drain accepted observations within a bounded grace period during teardown."""
        self.stopping.set()
        try:
            self.pending.put_nowait(None)
        except Full:
            # A full queue already guarantees wakeup.
            pass
        self.thread.join(timeout=0.25)
        if self.thread.is_alive():
            self.incomplete.set()
            # The same volume can stall both SQLite and the warning sidecar.
            # Never run either kind of I/O on the shutdown caller.
            threading.Thread(target=self.journal.mark_incomplete, daemon=True).start()

    def _run(self) -> None:
        """Retry briefly with unchanged identities and maintain retention on a monotonic timer."""
        deadline = time.monotonic()
        warning_sent = False
        while True:
            batch = []
            try:
                item = self.pending.get(timeout=max(0.0, deadline - time.monotonic()))
                if item is not None:
                    batch.append(item)
                while len(batch) < 64:
                    item = self.pending.get_nowait()
                    if item is not None:
                        batch.append(item)
            except Empty:
                pass
            due = time.monotonic() >= deadline
            if batch or due:
                transitions = tuple(item for item, _ in batch)
                for attempt in range(3):
                    if self.journal.persist(transitions, self.clock(), expire=due):
                        for _, committed in batch:
                            committed.set()
                        if due:
                            deadline = time.monotonic() + self.interval
                        break
                    self.incomplete.set()
                    if self.stopping.is_set() or attempt == 2:
                        if due:
                            deadline = time.monotonic() + min(self.interval, 60)
                        break
                    self.stopping.wait(0.05)
            if self.incomplete.is_set() and not warning_sent:
                self.journal.mark_incomplete()
                warning_sent = True
            if self.stopping.is_set() and self.pending.empty():
                return
