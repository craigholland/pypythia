"""Own one independent append-only SQLite stream. Never create missing media on retry."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from backend.adapters.database import protect
from backend.adapters.exposure_volume import independent
from backend.adapters.paths import Storage
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import AccessEvent, AccessHistory, Checkpoint, Period, Reason


def _encode(item: AccessEvent) -> str:
    """Canonical v1 payload, also binding the decision to its reason."""
    return json.dumps(
        [
            str(item.event_id),
            item.caller,
            item.instrument,
            item.period.start_us,
            item.period.end_us,
            item.version,
            item.split_revision,
            item.occurred_us,
            item.reason.decision,
            item.reason.value,
        ],
        separators=(",", ":"),
    )


def _decode(payload: str) -> AccessEvent:
    """Validate all fields before any replay into PostgreSQL."""
    key, caller, pair, start, end, version, split, at, _, reason = json.loads(payload)
    item = AccessEvent(
        UUID(key), caller, pair, Period(start, end), version, split, at, Reason(reason)
    )
    if _encode(item) != payload:
        raise ExposureFailure("Invalid independent event")
    return item


def _digest(value: str) -> str:
    """Detect accidental damage, including a changed event or prefix."""
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Mirror:
    """Only the original runtime, stream and verified physical volume may resume writes."""

    root: Path
    storage: Storage
    volume: str
    stream: str

    @property
    def path(self) -> Path:
        """Keep the permanent file outside replaceable backup sets."""
        return self.root / "Exposure" / "history.sqlite3"

    @property
    def initial(self) -> str:
        """Bind even an empty sequence to a specific enrolled stream."""
        return _digest(f"exposure-v1/{self.stream}/{self.volume}")

    @classmethod
    def enrolled(cls, settings: dict, storage: Storage) -> Mirror:
        """Load saved identifiers only. Defer all independent storage I/O."""
        spec = settings["exposure_mirror"]
        return cls(
            Path(spec["root"]), storage, spec["volume"], settings["runtime_id"] + "/" + spec["id"]
        )

    @classmethod
    def create(cls, root: Path, storage: Storage, runtime_id: str) -> dict:
        """Enroll a fresh protected directory once, without adopting or replacing a file."""
        volume = independent(root, storage)
        key = uuid4().hex
        mirror = cls(root, storage, volume, runtime_id + "/" + key)
        mirror.path.parent.mkdir()
        protect(mirror.path.parent)
        mirror.path.touch(exist_ok=False)
        with mirror._transaction() as db:
            db.execute("CREATE TABLE tip (sequence INTEGER NOT NULL, digest TEXT NOT NULL)")
            db.execute("INSERT INTO tip VALUES (0,?)", (mirror.initial,))
            db.execute(
                "CREATE TABLE events (sequence INTEGER PRIMARY KEY, "
                "id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL)"
            )
        return {"root": str(root), "volume": volume, "id": key}

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Require the existing sole file on its original disk and commit before confirming."""
        path = self.path
        try:
            if (
                independent(self.root, self.storage) != self.volume
                or path.resolve(strict=True) != path
                or path.parent.is_junction()
                or not path.is_file()
                or path.stat().st_nlink != 1
            ):
                raise ExposureFailure("Wrong independent record location")
            with closing(
                sqlite3.connect(
                    path.as_uri() + "?mode=rw", uri=True, timeout=2, isolation_level=None
                )
            ) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=EXTRA")
                if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                    raise ExposureFailure("Unexpected independent journal format")
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.execute("COMMIT")
        except (
            sqlite3.Error,
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            RecursionError,
        ) as exc:
            raise ExposureFailure("Independent record unavailable or damaged") from exc

    def merge(self, local: AccessHistory, survivor: AccessHistory | None = None) -> AccessHistory:
        """Verify every prefix, append missing IDs atomically and return the confirmed union."""
        with self._transaction() as db:
            events: dict[UUID, AccessEvent] = {}
            digest = self.initial
            sources = (local, survivor) if survivor is not None else (local,)
            pending = {s.checkpoint for s in sources if s.checkpoint is not None}
            pending.discard(Checkpoint(0, digest))
            for seq, key, payload, saved in db.execute("SELECT * FROM events ORDER BY sequence"):
                item = _decode(payload)
                digest = _digest(digest + payload)
                if (
                    seq != len(events) + 1
                    or key != str(item.event_id)
                    or digest != saved
                    or item.event_id in events
                ):
                    raise ExposureFailure("Invalid independent sequence")
                events[item.event_id] = item
                pending.discard(Checkpoint(seq, digest))
            if pending or db.execute("SELECT * FROM tip").fetchall() != [(len(events), digest)]:
                raise ExposureFailure("Missing or incompatible independent prefix")
            previous = len(events)
            for item in (event for source in sources for event in source.events):
                if item.event_id in events:
                    if events[item.event_id] != item:
                        raise ExposureFailure("Conflicting independent event")
                    continue
                payload = _encode(item)
                digest = _digest(digest + payload)
                inserted = db.execute(
                    "INSERT INTO events VALUES (?,?,?,?)",
                    (len(events) + 1, str(item.event_id), payload, digest),
                )
                if inserted.rowcount != 1:
                    raise ExposureFailure("Independent event was not saved")
                events[item.event_id] = item
            tip = Checkpoint(len(events), digest)
            if previous != len(events):
                updated = db.execute(
                    "UPDATE tip SET sequence=?, digest=?", (tip.sequence, tip.digest)
                )
                if updated.rowcount != 1:
                    raise ExposureFailure("Independent tip was not saved")
        return AccessHistory(tuple(events.values()), tip)
