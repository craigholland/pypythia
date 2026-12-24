"""Compute the complete scope of one window read without consulting a dataset."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from backend.domain.errors import CancelledRead
from backend.domain.exposure import INSTRUMENTS, Period, Reason
from backend.domain.market_time import FxCalendar, Timeframe

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)
type Position = tuple[int, int]


@dataclass(frozen=True)
class ReadControl:
    """Check progress and interrupt blocking reads on this call's termination."""

    active: Callable[[], bool]
    on_finish: Callable[[Callable[[], None]], bool]

    def __call__(self) -> None:
        """Stop the read when its caller is no longer waiting."""
        if not self.active():
            raise CancelledRead


def identifier(value: str) -> bool:
    """Keep untrusted names within the limits of the read and evidence contracts."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.isprintable()
        and len(value.encode()) <= 128
    )


@dataclass(frozen=True)
class ReadPolicy:
    """One approved local split for all instruments. Gaps remain unassigned."""

    revision: str
    development: Period
    validation: Period
    first_protected: Period
    second_protected: Period

    def __post_init__(self):
        """Reject unordered, empty or overlapping classifications."""
        periods = self.periods
        if not identifier(self.revision) or any(
            a.end_us > b.start_us for a, b in zip(periods, periods[1:], strict=False)
        ):
            raise ValueError("Invalid market split")

    @property
    def periods(self) -> tuple[Period, ...]:
        """Return the four distinct chronological assignments."""
        return self.development, self.validation, self.first_protected, self.second_protected

    def refusal(self, span: Period) -> Reason | None:
        """Classify a whole contributing span, never just the requested first tick."""
        for period, reason in zip(
            self.periods, (None, Reason.VALIDATION, Reason.PROTECTED, Reason.PROTECTED), strict=True
        ):
            if period.start_us <= span.start_us and span.end_us <= period.end_us:
                return reason
        return Reason.MIXED if any(p.overlaps(span) for p in self.periods) else Reason.UNKNOWN


@dataclass(frozen=True)
class Selection:
    """Immutable read inputs including backend-supplied warm-up and scale spans.

    Inspection has no clocks or cursor. A step searches the full selected range.
    """

    request_id: str
    version: str
    instrument: str
    revision: str
    period: Period
    limit: int
    clocks: tuple[Timeframe, ...] = ()
    cursor: Position | None = None
    advance: bool = False
    support: tuple[Period, ...] = ()

    def __post_init__(self):
        """Validate shape before access decisions or storage lookups."""
        if (
            not all(identifier(s) for s in (self.request_id, self.version, self.revision))
            or self.instrument not in INSTRUMENTS
            or type(self.limit) is not int
            or not 1 <= self.limit <= 256
            or type(self.advance) is not bool
            or type(self.clocks) is not tuple
            or len(set(self.clocks)) != len(self.clocks)
            or not all(isinstance(c, Timeframe) for c in self.clocks)
            or bool(self.clocks) != (self.cursor is not None)
            or self.advance
            and self.cursor is None
            or not isinstance(self.period, Period)
            or type(self.support) is not tuple
            or not all(isinstance(p, Period) for p in self.support)
        ):
            raise ValueError("Invalid market selection")
        if self.cursor is not None:
            at, sequence = self.cursor
            if (
                type(self.cursor) is not tuple
                or type(at) is not int
                or not -(2**63) <= at < 2**63
                or type(sequence) is not int
                or not 0 <= sequence < 2**64
            ):
                raise ValueError("Invalid market position")

    def intervals(self, calendar: FxCalendar) -> Period:
        """Bound every intersecting full bar, including unfinished bars and weekly edges.

        Interior bars cannot extend beyond the hull. A closed-market endpoint
        adds nothing. Cursor checks use the local split even on an empty chart.
        """
        spans = (self.period, *self.support)
        start = min(p.start_us for p in spans)
        end = max(p.end_us for p in spans)
        for span in spans:
            for edge in (span.start_us, span.end_us - 1):
                for clock in self.clocks:
                    interval = calendar.interval(_EPOCH + edge * _US, clock)
                    if interval:
                        start = min(start, (interval.start - _EPOCH) // _US)
                        end = max(end, (interval.end - _EPOCH) // _US)
        return Period(start, end)

    def contributions(self, calendar: FxCalendar) -> Period:
        """Check the cursor as well as the full intervals that a reader may need."""
        span = self.intervals(calendar)
        start, end = span.start_us, span.end_us
        if self.cursor is not None:
            at = self.cursor[0]
            start = min(start, at)
            end = max(end, at + 1)
        return Period(start, end)


@dataclass(frozen=True)
class Development:
    """Trusted local catalog projection. Never pass an all-period manifest to a reader."""

    version: str
    instrument: str
    revision: str
    period: Period
    calendar: str
    availability: str
    access: str
    period_id: str


@dataclass(frozen=True)
class Permit:
    """The only input to the window reader and its cache, scoped to this launch."""

    caller: str
    launch: str
    selection: Selection
    contributing: Period
    dataset: Development
