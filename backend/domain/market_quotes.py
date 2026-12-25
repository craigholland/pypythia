"""Lossless monthly quote handoff and price-free FX coverage rules."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from backend.domain.market_time import AVAILABILITY_RULE, FxCalendar, ReplayCursor, Timeframe

IMPORTER = "histdata-month-v1"
GAP_THRESHOLD = timedelta(minutes=5)
NONPOSITIVE_SECONDS = "nonpositive-second-labels"


class SideOrder(StrEnum):
    """One interpretation of the two source price columns."""

    BID_FIRST = "bid-first"
    ASK_FIRST = "ask-first"

    def at(self, row: int) -> SideOrder:
        """Use the same layout for every physical row of a uniform source."""
        return self

    def bid_ask(self, first: Decimal, second: Decimal) -> tuple[Decimal, Decimal]:
        """Read the two original values in the declared layout without sorting them."""
        return (first, second) if self is SideOrder.BID_FIRST else (second, first)


@dataclass(frozen=True)
class SideSwitch:
    """A reviewed boundary between two consecutive source column layouts."""

    switch_row: int
    before: SideOrder
    after: SideOrder
    review_sha256: str
    evidence_sha256: str

    def at(self, row: int) -> SideOrder:
        """Resolve by original one-based row, independently of timestamp order."""
        return self.before if row < self.switch_row else self.after

    @property
    def value(self) -> str:
        """Bind both layouts and their first rows to the decoded digest."""
        return f"{self.before.value}@1,{self.after.value}@{self.switch_row}"


@dataclass(frozen=True, slots=True, repr=False)
class Quote:
    """One immutable observation with its archive, original position and exact decimals."""

    source_sha256: str
    row_number: int
    raw_timestamp: str
    fractional_digits: int
    position: ReplayCursor
    bid: Decimal
    ask: Decimal
    source_volume: Decimal
    exact_duplicate: bool


class Finding(StrEnum):
    """Keep unresolved input separate from implementation and reviewed source faults."""

    UNRESOLVED = "unresolved"
    IMPORTER_DEFECT = "importer-defect"
    VENDOR_DEFECT = "confirmed-vendor-defect"


@dataclass(frozen=True)
class Quarantine:
    """Blocking result without partial rows, source text, paths or exception details."""

    reason: str
    source_sha256: str | None = None
    row_number: int | None = None
    finding: Finding = Finding.UNRESOLVED
    source_rows: int | None = None

    def confirm_vendor_defect(self, reviewed_sha256: str) -> Quarantine:
        """Record an external determination for the same bytes without granting exclusion."""
        if (
            self.finding != Finding.UNRESOLVED
            or not reviewed_sha256
            or reviewed_sha256 != self.source_sha256
        ):
            raise ValueError("Expected an independently reviewed unresolved source")
        return replace(self, finding=Finding.VENDOR_DEFECT)


@dataclass(frozen=True)
class Gap:
    """More than five minutes between observations or reviewed coverage boundaries."""

    before: datetime
    after: datetime
    closed: timedelta
    open_elapsed: timedelta

    @property
    def unexplained(self) -> bool:
        """Apply the same reporting threshold after subtracting scheduled closures."""
        return self.open_elapsed > GAP_THRESHOLD


def observation_gap(before: datetime, after: datetime, calendar: FxCalendar) -> Gap | None:
    """Split a long interval across every regular trading week it intersects."""
    if after <= before:
        raise ValueError("Expected increasing observation times")
    if after - before <= GAP_THRESHOLD:
        return None
    start = before
    trading = timedelta()
    while start < after:
        week = calendar.interval(start, Timeframe.WEEK)
        if week is None:
            # A weekend can span 49 hours. Three days later is inside the next week.
            week = calendar.interval(start + timedelta(days=3), Timeframe.WEEK)
            if week is None:
                raise ValueError("Expected a trading week after the weekend")
            start = week.start
            if start >= after:
                break
        trading += min(after, week.end) - start
        start = week.end
    return Gap(before, after, after - before - trading, trading)


@dataclass(frozen=True)
class Coverage:
    """Time bounds and counts across all appearances of each distinct instant."""

    first_utc: datetime
    last_utc: datetime
    outside_session: int
    tied_groups: int
    repeated_timestamps: int
    identical_duplicates: int
    differing_price_groups: int
    gaps: tuple[Gap, ...]


@dataclass(frozen=True)
class AppliedCorrection:
    """Price-free provenance included in the identity of corrected datasets."""

    row: int
    review_sha256: str
    prices: bool
    timestamp: bool


@dataclass(frozen=True)
class ReviewedRows:
    """An approved contiguous physical run, independently of its time coverage."""

    source_rows: int
    first_row: int
    last_row: int
    first_stamp: str
    last_stamp: str
    reason: str
    approval: str
    review_sha256: str
    evidence_sha256: str

    @property
    def count(self) -> int:
        """Count every excluded physical row, including identical duplicates."""
        return self.last_row - self.first_row + 1


@dataclass(frozen=True)
class RangeExclusion(ReviewedRows):
    """Preserve the original single-interval representation for minute labels."""

    start_us: int
    end_us: int

    @property
    def intervals(self) -> tuple[tuple[int, int], ...]:
        """Return the half-open interval occupied by the minute block."""
        return ((self.start_us, self.end_us),)


@dataclass(frozen=True)
class SecondExclusion(ReviewedRows):
    """Record separate half-open seconds with no enclosing exclusion interval."""

    intervals: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Quality:
    """Price-free evidence for one verified file and its decoded stream."""

    instrument: str
    month: str
    source_sha256: str
    csv_sha256: str
    decoded_sha256: str
    calendar: str
    order: SideOrder | SideSwitch
    fractional_digits: int
    price_scale: int
    volume_available: bool
    rows: int
    timestamp_reversals: int
    coverage: Coverage
    importer: str = IMPORTER
    availability: str = AVAILABILITY_RULE
    corrections: tuple[AppliedCorrection, ...] = ()
    exclusion: RangeExclusion | SecondExclusion | None = None

    @property
    def source_rows(self) -> int:
        """Reserve sequence space for the entire original file."""
        return self.rows if self.exclusion is None else self.exclusion.source_rows

    def physical_row(self, ordinal: int) -> int:
        """Map a one-based retained ordinal to the original one-based CSV row."""
        if self.exclusion and ordinal >= self.exclusion.first_row:
            return ordinal + self.exclusion.count
        return ordinal

    def gap_to(self, following: Quality, calendar: FxCalendar) -> Gap | None:
        """Check coverage between ordered files, including entirely missing months."""
        if (
            self.instrument != following.instrument
            or self.month >= following.month
            or self.calendar != following.calendar
            or self.calendar != calendar.identity
        ):
            raise ValueError("Expected ordered months for the same instrument and calendar")
        return observation_gap(self.coverage.last_utc, following.coverage.first_utc, calendar)
