"""Market event time, replay visibility and half-open FX bar intervals."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from enum import StrEnum

from backend.domain.exposure import Period

SOURCE_ZONE = timezone(timedelta(hours=-5))
AVAILABILITY_RULE = "histdata-recorded-time-v1"
ARCHIVE_RULE = "histdata-development-ny-v2"
SESSION_RULE = "fx-new-york-1700-v1"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)


def _require_utc(value: datetime) -> None:
    """Reject wall clocks and local offsets before any ordering or arithmetic."""
    if value.tzinfo is not UTC:
        raise ValueError("Expected an instant normalized to UTC")


def micros(instant: datetime) -> int:
    """Convert a normalized instant to signed UTC microseconds without floating point."""
    _require_utc(instant)
    return (instant - _EPOCH) // _US


@dataclass(frozen=True)
class SourceClock:
    """Interpret only development labels with the injected historical New York rules."""

    new_york: tzinfo
    development: Period | None

    @property
    def rule(self) -> str:
        """Identify the conversion policy separately from the pinned calendar revision."""
        return ARCHIVE_RULE if self.development is not None else AVAILABILITY_RULE

    def reviewed(self, instant: datetime) -> bool:
        """Limit the change to the approved half-open UTC period."""
        span = self.development
        return span is not None and span.start_us <= micros(instant) < span.end_us

    def month_start(self, year: int, month: int) -> datetime:
        """Resolve source midnight even if it precedes the first eligible observation."""
        start = datetime(year, month, 1, tzinfo=SOURCE_ZONE)
        fixed = start.astimezone(UTC)
        if self.reviewed(fixed):
            return start.replace(tzinfo=self.new_york).astimezone(UTC)
        return fixed

    def instant(self, wall: datetime) -> datetime:
        """Resolve a raw label without promoting a later observation to development.

        Anchor eligibility to the original fixed-offset interpretation. Both
        a missing hour and a repeated hour produce two different fold offsets.
        Neither has a unique source instant without further evidence.
        """
        if wall.tzinfo is not None:
            raise ValueError("Expected a source wall time without an offset")
        fixed = wall.replace(tzinfo=SOURCE_ZONE).astimezone(UTC)
        if not self.reviewed(fixed):
            return fixed
        local = wall.replace(tzinfo=self.new_york, fold=0)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("Nonexistent or ambiguous source time")
        instant = local.astimezone(UTC)
        if not self.reviewed(instant):
            raise ValueError("Source clock crosses an access boundary")
        return instant

    def wall_at(self, instant: datetime) -> datetime:
        """Project an approved absolute correction into its owning source month."""
        _require_utc(instant)
        if not self.reviewed(instant):
            return instant.astimezone(SOURCE_ZONE).replace(tzinfo=None)
        wall = instant.astimezone(self.new_york).replace(tzinfo=None)
        if instant < self.month_start(wall.year, wall.month):
            raise ValueError("Correction precedes its source month")
        return wall


@dataclass(frozen=True, order=True)
class ReplayCursor:
    """Inclusive position in one instrument and version, ordered by availability then row."""

    available_at: datetime
    sequence: int

    def __post_init__(self) -> None:
        """Reject ambiguous times and non-integer or negative source positions."""
        _require_utc(self.available_at)
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("Expected a nonnegative source sequence")


@dataclass(frozen=True)
class SourceTime:
    """Recorded HistData wall time with its original fractional precision."""

    recorded: datetime
    fractional_digits: int

    def __post_init__(self) -> None:
        """Reject offsets and fractions that do not fit the declared source resolution."""
        if self.recorded.tzinfo is not None:
            raise ValueError("Expected a source wall time without an offset")
        digits = self.fractional_digits
        if type(digits) is not int or not 0 <= digits <= 6:
            raise ValueError("Unsupported source precision")
        if self.recorded.microsecond % 10 ** (6 - digits):
            raise ValueError("Fraction exceeds source precision")

    def position(self, sequence: int, clock: SourceClock | None = None) -> ReplayCursor:
        """Use the selected clock, retaining fixed-offset behavior for legacy callers."""
        instant = (clock or SourceClock(SOURCE_ZONE, None)).instant(self.recorded)
        return ReplayCursor(instant, sequence)


class Timeframe(StrEnum):
    """Bar clocks supported by a synchronized market snapshot."""

    WEEK = "1W"
    DAY = "1D"
    FOUR_HOURS = "4H"
    HOUR = "1H"
    FIFTEEN_MINUTES = "15m"
    FIVE_MINUTES = "5m"


_INTRADAY = {
    Timeframe.FOUR_HOURS: timedelta(hours=4),
    Timeframe.HOUR: timedelta(hours=1),
    Timeframe.FIFTEEN_MINUTES: timedelta(minutes=15),
    Timeframe.FIVE_MINUTES: timedelta(minutes=5),
}


@dataclass(frozen=True)
class BarInterval:
    """UTC event-time bounds with an inclusive start and an exclusive end."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Require a nonempty UTC interval."""
        _require_utc(self.start)
        _require_utc(self.end)
        if self.start >= self.end:
            raise ValueError("Expected a nonempty bar interval")

    def final_available(self, cursor: ReplayCursor, ready: ReplayCursor) -> bool:
        """Gate final values on close and the last required input or delivery position."""
        return self.end <= cursor.available_at and ready <= cursor


@dataclass(frozen=True)
class FxCalendar:
    """New York session rules with the time-zone revision supplied by the caller."""

    new_york: tzinfo
    zone_version: str

    @property
    def identity(self) -> str:
        """Return both rule revisions for a published dataset manifest."""
        return f"{SESSION_RULE}/{self.zone_version}"

    def interval(self, instant: datetime, timeframe: Timeframe) -> BarInterval | None:
        """Find the trading interval for a UTC event, or None during the weekend.

        Resolve 17:00 in New York before converting each boundary to UTC.
        Session rules apply independently of the source clock.
        """
        _require_utc(instant)
        if not isinstance(timeframe, Timeframe):
            raise ValueError("Unknown timeframe")
        local = instant.astimezone(self.new_york)
        opening = local.replace(hour=17, minute=0, second=0, microsecond=0, fold=0)
        if local.hour < 17:
            opening -= timedelta(days=1)
        # Sunday through Thursday open sessions. Friday and Saturday do not.
        day = (opening.weekday() + 1) % 7
        if day >= 5:
            return None
        if timeframe is Timeframe.WEEK:
            sunday = opening - timedelta(days=day)
            return BarInterval(sunday.astimezone(UTC), (sunday + timedelta(days=5)).astimezone(UTC))
        start = opening.astimezone(UTC)
        end = (opening + timedelta(days=1)).astimezone(UTC)
        if timeframe is Timeframe.DAY:
            return BarInterval(start, end)
        width = _INTRADAY[timeframe]
        left = start + ((instant - start) // width) * width
        return BarInterval(left, min(left + width, end))
