"""Stage a complete market version before exposing it in the local catalog."""

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from backend.adapters import maintenance, market_catalog
from backend.adapters.backup_files import ordinary
from backend.adapters.market_parquet import SCHEMAS, WRITER, partitions
from backend.domain.exposure import Period
from backend.domain.market_bars import (
    PERIOD_IDS,
    CompletedBars,
    MonthlyBars,
    Publication,
    micros,
    scaled,
)
from backend.domain.market_quotes import IMPORTER, Finding, Gap, Quality, Quarantine, SideOrder
from backend.domain.market_time import FxCalendar, SourceClock
from backend.market_data.histdata import Month


@dataclass(frozen=True)
class Absence:
    """A surveyed missing month or one specifically approved, verified source defect."""

    month: str
    defect: Quarantine | None = None
    approval: str = ""
    evidence_sha256: str = ""

    def __post_init__(self):
        """Never turn ambiguity, malformed approval or importer failure into an exclusion."""
        if self.defect is None:
            if self.approval or self.evidence_sha256:
                raise ValueError("Missing month cannot carry an exclusion")
        elif (
            self.defect.finding != Finding.VENDOR_DEFECT
            or not self.defect.reason.strip()
            or not re.fullmatch("[0-9a-f]{64}", self.defect.source_sha256 or "")
            or not re.fullmatch("[0-9a-f]{64}", self.evidence_sha256)
            or not self.approval.strip()
        ):
            raise ValueError("Expected approved exclusion of a verified source defect")


def _bounds(month: str, clock: SourceClock) -> tuple[int, int]:
    """Resolve each midnight independently, including months that change offset."""
    if not re.fullmatch("[0-9]{6}", month):
        raise ValueError("Invalid source month")
    start = datetime.strptime(month, "%Y%m")
    end = (start + timedelta(days=32)).replace(day=1)
    return micros(clock.month_start(start.year, start.month)), micros(
        clock.month_start(end.year, end.month)
    )


def _encode(value):
    """Keep clock evidence in exact microseconds."""
    if isinstance(value, datetime):
        return micros(value)
    if isinstance(value, timedelta):
        return value // timedelta(microseconds=1)
    raise TypeError("Unsupported market metadata")


def _stream(month: Month, plan: Publication, first: int, bars: CompletedBars, append) -> None:
    """Check the C2 ordered digest while persisting every original observation."""
    quality = month.quality
    month.verify_snapshot()
    reviews = {c.row: c for c in quality.corrections}
    decoded = hashlib.sha256()
    count = 0
    duplicates = 0
    for q in month.rows(first):
        count += 1
        physical = quality.physical_row(count)
        duplicates += int(q.exact_duplicate)
        if (
            q.row_number != physical
            or q.raw_timestamp[:6] != quality.month
            or q.position.sequence != first + physical - 1
            or q.source_sha256 != quality.source_sha256
        ):
            raise ValueError("Changed source ordering")
        at = micros(q.position.available_at)
        period = plan.classify(at)
        change = reviews.get(physical)
        stamp = q.raw_timestamp
        if change and change.timestamp:
            original = datetime.fromisoformat(stamp[:15] + ("." + stamp[15:] if stamp[15:] else ""))
            if plan.classify(micros(month.clock.instant(original))) != period:
                raise ValueError("Time correction crosses an access boundary")
            stamp = month.clock.wall_at(q.position.available_at).isoformat()
        canonical = quality.order.at(physical) == SideOrder.BID_FIRST or (change and change.prices)
        left, right = (q.bid, q.ask) if canonical else (q.ask, q.bid)
        decoded.update(
            f"{physical},{stamp},{left:f},{right:f},{q.source_volume:f}\n".encode("ascii")
        )
        bid, ask = scaled(q.bid, plan.price_scale), scaled(q.ask, plan.price_scale)
        if ask < bid:
            raise ValueError("Negative spread")
        append(
            period,
            "ticks",
            dict(
                available_us=at,
                source_sequence=q.position.sequence,
                bid=bid,
                ask=ask,
                volume=format(q.source_volume, "f"),
                source_sha256=q.source_sha256,
                source_row=physical,
                raw_timestamp=q.raw_timestamp,
                fractional_digits=q.fractional_digits,
                exact_duplicate=q.exact_duplicate,
            ),
            at,
            at + 1,
        )
        bars.observe(q, period, bid, ask)
    decoded.update(quality.order.value.encode("ascii"))
    if (
        not count
        or count != quality.rows
        or duplicates != quality.coverage.identical_duplicates
        or decoded.hexdigest() != quality.decoded_sha256
    ):
        raise ValueError("Changed decoded rows")


@dataclass(frozen=True)
class StagedMonth:
    """Verified tick inventory and bar contributions returned by a monthly writer."""

    quality: Quality
    first: int
    files: list[dict]
    bars: MonthlyBars


def stage_ticks(
    stage: Path, plan: Publication, calendar: FxCalendar, item: Month, begin: int, first: int
) -> StagedMonth:
    """Write this month's ticks, keeping cross-month bar finalization with the coordinator."""
    bars = CompletedBars(plan, calendar, begin)
    files: list[dict] = []
    with partitions(stage, item.quality.month, files) as append:
        _stream(item, plan, first, bars, append)
    return StagedMonth(item.quality, first, files, bars.take_month())


def _build(
    stage: Path,
    plan: Publication,
    calendar: FxCalendar,
    sources: Iterable[Month | StagedMonth | Absence],
    *,
    archive: bool = False,
) -> bytes:
    """Consume months in manifest order and hold incomplete calendar bars across files."""
    months: list[dict] = []
    files: list[dict] = []
    holes: list[Period] = []
    exclusions: list[Period] = []
    previous: Quality | None = None
    clock = SourceClock(calendar.new_york, plan.periods[0] if archive else None)
    through = None
    sequence = 0
    retained = 0
    for item in sources:
        if not isinstance(item, (Month, StagedMonth, Absence)) or (
            not isinstance(item, Absence) and archive != isinstance(item, StagedMonth)
        ):
            raise ValueError("Unresolved input blocks publication")
        name = item.month if isinstance(item, Absence) else item.quality.month
        start, end = _bounds(name, clock)
        if through is None:
            bars = CompletedBars(plan, calendar, start)
        elif start != through:
            raise ValueError("Account explicitly for every month in source order")
        through = end
        monthly_files: list[dict] = []
        with partitions(stage, name, monthly_files) as append:
            if isinstance(item, Absence):
                disposition = "approved-exclusion" if item.defect else "missing"
                months.append(
                    dict(**asdict(item), disposition=disposition, start_us=start, end_us=end)
                )
                holes.append(Period(start, end))
            else:
                q = item.quality
                if (
                    q.instrument != plan.instrument
                    or q.calendar != calendar.identity
                    or q.availability != clock.rule
                    or q.importer != IMPORTER
                    or not re.fullmatch("[a-f0-9]{64}", q.source_sha256)
                    or not re.fullmatch("[a-f0-9]{64}", q.csv_sha256)
                ):
                    raise ValueError("Wrong source or time interpretation")
                gap: Gap | None = previous.gap_to(q, calendar) if previous else None
                gaps = list(q.coverage.gaps)
                if gap:
                    gaps.append(gap)
                holes.extend(
                    Period(micros(g.before), micros(g.after)) for g in gaps if g.unexplained
                )
                if isinstance(item, StagedMonth):
                    if item.first != sequence or sum(f["rows"] for f in item.files) != q.rows:
                        raise ValueError("Changed monthly sequence or tick count")
                    monthly_files.extend(item.files)
                    bars.extend(item.bars)
                else:
                    _stream(item, plan, sequence, bars, append)
                metadata = asdict(q)
                if q.exclusion:
                    block = q.exclusion
                    if not archive or q.rows + block.count != block.source_rows:
                        raise ValueError("Invalid approved source interval")
                    for left, right in block.intervals:
                        if (
                            not start < left < right < end
                            or plan.classify(left) != "development"
                            or plan.classify(right - 1) != "development"
                        ):
                            raise ValueError("Invalid approved source interval")
                        exclusions.append(Period(left, right))
                else:
                    del metadata["exclusion"]
                if not q.corrections:
                    # Keep every unmodified v1 manifest byte-compatible.
                    del metadata["corrections"]
                months.append(
                    dict(
                        month=name,
                        start_us=start,
                        end_us=end,
                        disposition="imported",
                        first_sequence=sequence,
                        quality=metadata,
                        prior_gap=asdict(gap) if gap else None,
                    )
                )
                retained += q.rows
                sequence += q.source_rows
                previous = q
            for period, row in bars.finish(end, holes, exclusions):
                append(period, "bars", row, row["start_us"], row["end_us"])
        files.extend(sorted(monthly_files, key=lambda f: (f["period_id"], f["name"])))
        holes = [gap for gap in holes if gap.end_us > end - 7 * 86400_000_000]
        exclusions = [gap for gap in exclusions if gap.end_us > end - 7 * 86400_000_000]
    if not sequence:
        raise ValueError("No observations to publish")
    manifest = dict(
        kind="histdata-fx" if archive else "synthetic-fx",
        schema=1,
        writer=WRITER,
        importer=IMPORTER,
        calendar=calendar.identity,
        availability=clock.rule,
        instrument=plan.instrument,
        price_scale=plan.price_scale,
        revision=plan.revision,
        periods={key: asdict(p) for key, p in zip(PERIOD_IDS, plan.periods, strict=True)},
        columns={key: value.names for key, value in SCHEMAS.items()},
        rows=retained,
        months=months,
        files=files,
    )
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=_encode).encode()


def publish(plan: Publication, calendar: FxCalendar, sources: Iterable[Month | Absence]) -> str:
    """Publish one verified synthetic version without changing the active diagnostic fixture.

    A failure leaves at most a private staging tree or an unregistered immutable
    directory. Retry the identical inputs after an uncertain commit. Catalog
    readers see a version only when all files verify and registration commits.
    """
    return commit_version(lambda stage: _build(stage, plan, calendar, sources))


def commit_version(build: Callable[[Path], bytes]) -> str:
    """Keep staging, inventory verification and atomic registration under one catalog lock."""
    with maintenance.catalog_write() as storage:
        staging = storage.datasets / "Staging"
        ordinary(staging, directory=True)
        stage = staging / ("market-" + uuid4().hex)
        stage.mkdir()
        raw = build(stage)
        if len(raw) > 8 * 1024**2:
            raise ValueError("Market manifest exceeds the catalog read limit")
        manifest = stage / "manifest.json"
        with manifest.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        manifest.chmod(stat.S_IREAD)
        return market_catalog.register(storage.datasets, stage, raw)
