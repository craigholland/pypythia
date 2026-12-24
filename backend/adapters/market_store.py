"""Read price-free catalog projections and verified development partitions."""

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pyarrow.parquet as pq

from backend.adapters import runtime
from backend.adapters.development_files import FileRecord, development_file
from backend.adapters.market_parquet import SCHEMAS
from backend.domain.errors import MarketLimit, ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import Development, Permit, Position, ReadPolicy
from backend.domain.market_bars import PERIOD_IDS
from backend.domain.market_replay import Candle, MarketView, MonthSlice, Offer, Tick
from backend.domain.market_time import AVAILABILITY_RULE, Timeframe

# Bound transport before libpq allocates a result. Stream catalog rows one at a time.
_SELECT = """SELECT version,instrument,revision,
    CASE WHEN octet_length(manifest)<=8388608 THEN manifest END
    FROM market_versions """


def policy() -> ReadPolicy | None:
    """Read local approval independently of any catalog entry or exposure store."""
    try:
        value = runtime.read("settings.json")["market_policy"]
        return ReadPolicy(
            value["revision"],
            *(
                Period(**value[k])
                for k in ("development", "validation", "first_protected", "second_protected")
            ),
        )
    except KeyError, ValueError, TypeError, OSError:
        return None


def _offer(row, approval: ReadPolicy, calendar_id: str) -> tuple[Offer, dict] | None:
    """Validate one content-addressed manifest before projecting any of its metadata."""
    version, instrument, revision, raw = row
    if raw is None:
        raise MarketLimit
    if hashlib.sha256(raw).hexdigest() != version:
        raise ValueError("Invalid catalog digest")
    meta = json.loads(raw)
    if (
        meta["instrument"] != instrument
        or meta["revision"] != revision
        or meta["kind"] != "synthetic-fx"
        or meta["schema"] != 1
        or type(meta["price_scale"]) is not int
        or not 0 <= meta["price_scale"] <= 18
    ):
        raise ValueError("Unexpected catalog metadata")
    if (
        revision != approval.revision
        or meta["calendar"] != calendar_id
        or meta["availability"] != AVAILABILITY_RULE
        or tuple(Period(**meta["periods"][k]) for k in PERIOD_IDS) != approval.periods
    ):
        return None
    scope = Development(
        version,
        instrument,
        revision,
        approval.development,
        calendar_id,
        AVAILABILITY_RULE,
        "development",
        "development",
    )
    return Offer(scope, meta["price_scale"]), meta


class MarketStore:
    """Isolate PostgreSQL and Parquet from authorization and replay arithmetic."""

    def __init__(self, datasets: Path, calendar_id: str):
        """Bind only local storage and a pinned calendar."""
        self.datasets = datasets
        self.calendar_id = calendar_id

    def catalog(self, approval: ReadPolicy, check: Callable[[], None]) -> tuple[Offer, ...]:
        """Materialize a bounded price-free list from one database snapshot."""
        items = []
        with runtime.connection() as db, db.transaction(), db.cursor(name="catalog") as rows:
            db.execute("SET LOCAL statement_timeout='3s'")
            rows.itersize = 1
            rows.execute(
                _SELECT + "WHERE revision=%s ORDER BY instrument,version LIMIT 1025",
                (approval.revision,),
            )
            for i, row in enumerate(rows):
                check()
                if i >= 1024:
                    raise MarketLimit
                matched = _offer(row, approval, self.calendar_id)
                if matched:
                    items.append(matched[0])
        return tuple(items)

    def _get(self, version: str, instrument: str) -> tuple[Offer, dict] | None:
        """Consult the requested version only. Never resolve the active diagnostic alias."""
        approval = policy()
        if approval is None:
            raise ValueError("Approval unavailable")
        try:
            with runtime.connection() as db:
                db.execute("SET statement_timeout='3s'")
                row = db.execute(
                    _SELECT + "WHERE version=%s AND instrument=%s", (version, instrument)
                ).fetchone()
            if not row:
                return None
            matched = _offer(row, approval, self.calendar_id)
            if not matched:
                raise ValueError("Ineligible market metadata")
            return matched
        except (psycopg.Error, KeyError, TypeError) as error:
            raise ValueError("Catalog unavailable") from error

    def resolve(self, version: str, instrument: str) -> Development | None:
        """Supply the gate with price-free information and no file handles."""
        result = self._get(version, instrument)
        return result[0].scope if result else None

    def open(self, permit: Permit, check: Callable[[], None]) -> MarketView:
        """Discard all restricted records and whole-month quality before passing the view."""
        try:
            scope = permit.dataset
            current = self._get(scope.version, scope.instrument)
            if not current or current[0].scope != scope:
                raise ReadDenied
            offer, meta = current
            records = tuple(
                FileRecord(
                    scope.version,
                    scope.instrument,
                    f["access"],
                    f["period_id"],
                    Period(f["start_us"], f["end_us"]),
                    f["name"],
                    f["sha256"],
                )
                for f in meta["files"]
                if f["period_id"] == "development"
            )
            span = permit.selection.period
            months = tuple(
                MonthSlice(
                    Period(max(span.start_us, m["start_us"]), min(span.end_us, m["end_us"])),
                    m["disposition"],
                )
                for m in meta["months"]
                if m["start_us"] < span.end_us and m["end_us"] > span.start_us
            )
        except KeyError, TypeError, ValueError:
            raise ReadDenied from None
        parts = _Partitions(self.datasets, permit, records, check)
        return MarketView(offer.scale, months, parts.ticks, parts.finals)


class _Partitions:
    """Scan one permitted file at a time with bounded Arrow batches."""

    def __init__(
        self, root: Path, permit: Permit, records: tuple[FileRecord, ...], check: Callable[[], None]
    ):
        """Bind an immutable development-only file list for the duration of one read."""
        self.root, self.permit, self.records, self.check = root, permit, records, check

    def _rows(self, kind: str, span: Period, cursor: Position | None) -> Iterator[dict]:
        """Check cancellation during hashing and decoding. Skip files wholly in the future."""
        try:
            for record in self.records:
                self.check()
                if (
                    not record.name.startswith(kind + "-")
                    or not record.bounds.overlaps(span)
                    or cursor is not None
                    and record.bounds.start_us > cursor[0]
                ):
                    continue
                with (
                    development_file(self.root, self.permit, record, check=self.check) as stream,
                    pq.ParquetFile(stream, page_checksum_verification=True) as reader,
                ):
                    if reader.schema_arrow != SCHEMAS[kind]:
                        raise ReadDenied
                    for batch in reader.iter_batches(batch_size=2048, use_threads=False):
                        self.check()
                        yield from batch.to_pylist()
        except OSError, ValueError, KeyError, TypeError:
            raise ReadDenied from None

    def ticks(self, span: Period, cursor: Position | None) -> Iterator[Tick]:
        """Yield source order, enforcing the exact inclusive replay cutoff on every row."""
        for row in self._rows("ticks", span, cursor):
            pos = (row["available_us"], row["source_sequence"])
            if span.start_us <= pos[0] < span.end_us and (cursor is None or pos <= cursor):
                yield Tick(pos, row["bid"], row["ask"], row["exact_duplicate"], row["volume"])

    def finals(
        self, span: Period, cursor: Position, clocks: tuple[Timeframe, ...]
    ) -> Iterator[tuple[Timeframe, Candle]]:
        """Return intersecting completed rows whose close and delivery are both visible."""
        for row in self._rows("bars", span, cursor):
            ready = (row["available_us"], row["available_sequence"])
            if (
                row["timeframe"] in clocks
                and row["start_us"] < span.end_us
                and span.start_us < row["end_us"] <= cursor[0]
                and ready <= cursor
            ):
                prices = {k: v for k, v in row.items() if k.startswith(("bid_", "ask_", "spread_"))}
                yield (
                    Timeframe(row["timeframe"]),
                    Candle(
                        Period(row["start_us"], row["end_us"]),
                        ready,
                        True,
                        row["quote_count"],
                        prices,
                    ),
                )
