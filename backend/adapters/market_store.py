"""Read price-free catalog projections and verified development partitions."""

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from backend.adapters import runtime
from backend.adapters.development_files import FileRecord, development_file
from backend.adapters.market_parquet import SCHEMAS
from backend.adapters.market_projection import contributions
from backend.domain.errors import CancelledRead, MarketLimit, ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import Development, Permit, Position, ReadControl, ReadPolicy
from backend.domain.market_bars import PERIOD_IDS
from backend.domain.market_quotes import NONPOSITIVE_SECONDS
from backend.domain.market_replay import Candle, Contribution, MarketView, MonthSlice, Offer, Tick
from backend.domain.market_time import ARCHIVE_RULE, AVAILABILITY_RULE, Timeframe

# Bound transport before libpq allocates a result. Stream catalog rows one at a time.
_SELECT = """SELECT version,instrument,revision,
    CASE WHEN octet_length(manifest)<=8388608 THEN manifest END
    FROM market_versions """


def _connection(check: Callable[[], None] | None):
    """Attach cancellation to this one short-lived read connection before its first lookup."""

    def bind(db):
        """Do not share the handle with any other operation or with durable evidence."""

        def interrupt():
            """A normal completion finds an already closed connection."""
            if not db.closed:
                try:
                    db.cancel()
                except psycopg.Error:
                    # A close may race cancellation. The server also bounds lock waits.
                    pass

        if isinstance(check, ReadControl) and not check.on_finish(interrupt):
            raise CancelledRead
        if check:
            check()
        db.execute("SET statement_timeout='3s'")
        db.execute("SET lock_timeout='1500ms'")

    return runtime.connection(on_connect=bind)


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
        or meta["kind"] not in ("synthetic-fx", "histdata-fx")
        or meta["schema"] != 1
        or type(meta["price_scale"]) is not int
        or not 0 <= meta["price_scale"] <= 18
    ):
        raise ValueError("Unexpected catalog metadata")
    if (
        revision != approval.revision
        or meta["calendar"] != calendar_id
        or not (
            meta["availability"] == AVAILABILITY_RULE
            or (meta["kind"] == "histdata-fx" and meta["availability"] == ARCHIVE_RULE)
        )
        or tuple(Period(**meta["periods"][k]) for k in PERIOD_IDS) != approval.periods
    ):
        return None
    scope = Development(
        version,
        instrument,
        revision,
        approval.development,
        calendar_id,
        meta["availability"],
        "development",
        "development",
    )
    return Offer(scope, meta["price_scale"]), meta


def _excluded_intervals(gap: dict) -> tuple[tuple[int, int], ...]:
    """Accept only the verified minute or discrete-second manifest shapes."""
    if not isinstance(gap, dict) or gap.get("approval") != "approved":
        raise ReadDenied
    if gap.get("reason") == "minute-precision-mixed-order" and "intervals" not in gap:
        return ((gap["start_us"], gap["end_us"]),)
    spans = gap.get("intervals")
    if (
        gap.get("reason") != NONPOSITIVE_SECONDS
        or "start_us" in gap
        or "end_us" in gap
        or not isinstance(spans, (list, tuple))
        or len(spans) != 2
    ):
        raise ReadDenied
    for pair in spans:
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(type(v) is int for v in pair)
            or pair[0] % 1_000_000
            or pair[1] - pair[0] != 1_000_000
        ):
            raise ReadDenied
    return tuple((a, b) for a, b in spans)


def _slices(meta: dict, span: Period) -> Iterator[MonthSlice]:
    """Expose only intersecting coverage ranges, never source rows or approval details."""
    for month in meta["months"]:
        start, end = month["start_us"], month["end_us"]
        if start >= span.end_us or end <= span.start_us:
            continue
        disposition = month["disposition"]
        quality = month.get("quality", {})
        if not isinstance(quality, dict):
            raise ReadDenied
        gap = quality.get("exclusion")
        if gap is None:
            yield MonthSlice(Period(max(start, span.start_us), min(end, span.end_us)), disposition)
            continue
        if disposition != "imported":
            raise ReadDenied
        pieces = []
        cursor = start
        for left, right in _excluded_intervals(gap):
            if not start < left < right < end or left < cursor:
                raise ReadDenied
            if left > cursor:
                pieces.append((cursor, left, "imported"))
            pieces.append((left, right, "approved-exclusion"))
            cursor = right
        pieces.append((cursor, end, "imported"))
        for a, b, kind in pieces:
            if a < span.end_us and b > span.start_us:
                yield MonthSlice(Period(max(a, span.start_us), min(b, span.end_us)), kind)


class MarketStore:
    """Isolate PostgreSQL and Parquet from authorization and replay arithmetic."""

    def __init__(self, datasets: Path, calendar_id: str):
        """Bind only local storage and a pinned calendar."""
        self.datasets = datasets
        self.calendar_id = calendar_id

    def catalog(self, approval: ReadPolicy, check: Callable[[], None]) -> tuple[Offer, ...]:
        """Materialize a bounded price-free list from one database snapshot."""
        items = []
        with _connection(check) as db, db.transaction(), db.cursor(name="catalog") as rows:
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

    def _get(
        self, version: str, instrument: str, check: Callable[[], None] | None
    ) -> tuple[Offer, dict] | None:
        """Consult the requested version only. Never resolve the active diagnostic alias."""
        approval = policy()
        if approval is None:
            raise ValueError("Approval unavailable")
        try:
            with _connection(check) as db:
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
            if check:
                check()
            raise ValueError("Catalog unavailable") from error

    def resolve(
        self, version: str, instrument: str, check: Callable[[], None] | None = None
    ) -> Development | None:
        """Supply the gate with price-free information and no file handles."""
        result = self._get(version, instrument, check)
        return result[0].scope if result else None

    def open(self, permit: Permit, check: Callable[[], None]) -> MarketView:
        """Discard all restricted records and whole-month quality before passing the view."""
        try:
            scope = permit.dataset
            current = self._get(scope.version, scope.instrument, check)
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
            months = tuple(_slices(meta, span))
        except KeyError, TypeError, ValueError:
            raise ReadDenied from None
        parts = _Partitions(self.datasets, permit, records, check)
        return MarketView(offer.scale, months, parts.ticks, parts.finals, parts.projection)


class _Partitions:
    """Scan one permitted file at a time with bounded Arrow batches."""

    def __init__(
        self, root: Path, permit: Permit, records: tuple[FileRecord, ...], check: Callable[[], None]
    ):
        """Bind an immutable development-only file list for the duration of one read."""
        self.root, self.permit, self.records, self.check = root, permit, records, check

    def _groups(self, reader, span: Period, cursor: Position | None) -> list[int]:
        """Skip only verified tick groups whose extremes prove they cannot contribute.

        Source timestamps may reverse. Scan all group bounds independently,
        retaining ties and groups without statistics for exact row filtering.
        """
        result = []
        for i in range(reader.num_row_groups):
            self.check()
            stats = reader.metadata.row_group(i).column(0).statistics
            if (
                stats
                and stats.has_min_max
                and (
                    stats.max < span.start_us
                    or stats.min >= span.end_us
                    or cursor is not None
                    and stats.min > cursor[0]
                )
            ):
                continue
            result.append(i)
        return result

    def _batches(
        self, kind: str, span: Period, cursor: Position | None, *, replay: bool = False
    ) -> Iterator[pa.RecordBatch]:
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
                    groups = None
                    columns = None
                    if kind == "ticks":
                        groups = self._groups(reader, span, cursor)
                        columns = [
                            "available_us",
                            "source_sequence",
                            "bid",
                            "ask",
                        ]
                        if not replay:
                            columns.extend(("exact_duplicate", "volume"))
                    for batch in reader.iter_batches(
                        batch_size=2048, use_threads=False, row_groups=groups, columns=columns
                    ):
                        self.check()
                        yield batch
        except OSError, ValueError, KeyError, TypeError:
            raise ReadDenied from None

    def _rows(self, kind: str, span: Period, cursor: Position | None) -> Iterator[dict]:
        """Filter verified batches before creating Python rows, preserving physical order."""
        for batch in self._batches(kind, span, cursor):
            if kind == "ticks":
                start = end = batch.column("available_us")
            else:
                start, end = batch.column("start_us"), batch.column("end_us")
            if start.null_count or end.null_count:
                raise ReadDenied
            right = end.to_numpy()
            keep = right >= span.start_us if kind == "ticks" else right > span.start_us
            keep &= start.to_numpy() < span.end_us
            if keep.any():
                yield from batch.filter(pa.array(keep)).to_pylist()

    def projection(self, span: Period, cursor: Position) -> Iterator[Contribution]:
        """Reduce only eligible observations within the existing permit and read budget."""
        for batch in self._batches("ticks", span, cursor, replay=True):
            yield from contributions(batch, span, self.permit.selection.period, cursor)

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
