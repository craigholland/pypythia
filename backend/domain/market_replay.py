"""Price and coverage rules for an authorized, immutable FX selection."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backend.domain.errors import MarketLimit, NoNextQuote, ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import Development, Position, Selection
from backend.domain.market_bars import BarAccumulator, micros
from backend.domain.market_quotes import GAP_THRESHOLD, observation_gap
from backend.domain.market_time import FxCalendar, ReplayCursor, Timeframe

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)
_WIDTH = GAP_THRESHOLD // _US
MAX_ROWS = 16_384


def instant(at: int) -> datetime:
    """Decode UTC microseconds without rounding."""
    return _EPOCH + at * _US


@dataclass(frozen=True, slots=True)
class Offer:
    """Only the development projection can leave catalog resolution."""

    scope: Development
    scale: int


@dataclass(frozen=True, slots=True)
class MonthSlice:
    """Authorized coverage with no prices or whole-file totals."""

    period: Period
    disposition: str


@dataclass(frozen=True, slots=True)
class Tick:
    """One scaled observation in original source order."""

    position: Position
    bid: int
    ask: int
    duplicate: bool
    volume: str


@dataclass(frozen=True, slots=True)
class Contribution:
    """One actual price pair and its share of a block's exact observation count."""

    position: Position
    bid: int
    ask: int
    count: int


@dataclass(frozen=True, slots=True)
class Candle:
    """A complete market interval with its cursor-visible contents."""

    period: Period
    available: Position
    final: bool
    count: int
    prices: dict[str, int]


@dataclass(frozen=True, slots=True)
class Gap:
    """An elapsed segment known at its exclusive end."""

    period: Period
    reason: str


@dataclass(frozen=True, slots=True)
class Series:
    """Rows in merged wire order and coverage for the entire clock."""

    clock: Timeframe
    coverage: str
    rows: tuple[Candle | Gap, ...]


@dataclass(frozen=True, slots=True)
class Report:
    """Inspection statistics limited to the requested part of a month."""

    month: MonthSlice
    counts: dict[str, int]


@dataclass(frozen=True)
class MarketView:
    """Bound data sources for one permit. Tick order follows the source."""

    scale: int
    months: tuple[MonthSlice, ...]
    ticks: Callable[[Period, Position | None], Iterable[Tick]]
    finals: Callable[[Period, Position, tuple[Timeframe, ...]], Iterable[tuple[Timeframe, Candle]]]
    projection: Callable[[Period, Position], Iterable[Contribution]] | None = None

    def contributions(self, span: Period, cursor: Position) -> Iterable[Contribution]:
        """Keep inspection and next-quote selection on the original, unabridged source."""
        if self.projection:
            return self.projection(span, cursor)
        return (Contribution(t.position, t.bid, t.ask, 1) for t in self.ticks(span, cursor))


def inspect_month(
    view: MarketView, month: MonthSlice, calendar: FxCalendar, check: Callable[[], None]
) -> Report:
    """Count ties and reversals in the slice and inspect gaps in time order."""
    counts = dict(
        rows=0,
        repeated_timestamps=0,
        identical_duplicates=0,
        timestamp_reversals=0,
        unexplained_gaps=0,
        outside_session=0,
        volume_available=0,
        tied_groups=0,
        differing_price_groups=0,
        scheduled_closures=0,
    )
    if month.disposition != "imported":
        return Report(month, counts)
    groups: dict[int, tuple[int, int, int, bool]] = {}
    previous = None
    for tick in view.ticks(month.period, None):
        at = tick.position[0]
        counts["rows"] += 1
        counts["timestamp_reversals"] += int(previous is not None and at < previous)
        counts["identical_duplicates"] += int(tick.duplicate)
        if Decimal(tick.volume):
            counts["volume_available"] = 1
        previous = at
        if at in groups:
            n, bid, ask, different = groups[at]
            counts["repeated_timestamps"] += 1
            counts["tied_groups"] += int(n == 1)
            if not different and (bid, ask) != (tick.bid, tick.ask):
                counts["differing_price_groups"] += 1
                different = True
            groups[at] = (n + 1, bid, ask, different)
        else:
            if len(groups) >= 500_000:
                raise MarketLimit
            groups[at] = (1, tick.bid, tick.ask, False)
    prior = None
    week = None
    for index, at in enumerate(sorted(groups)):
        if index % 1024 == 0:
            check()
        stamp = instant(at)
        if week is None or stamp >= week.end:
            week = calendar.interval(stamp, Timeframe.WEEK)
        if week is None:
            counts["outside_session"] += groups[at][0]
        if prior and (gap := observation_gap(prior, stamp, calendar)):
            counts["scheduled_closures"] += int(bool(gap.closed))
            counts["unexplained_gaps"] += int(gap.unexplained)
        prior = stamp
    return Report(month, counts)


def _sessions(calendar: FxCalendar, start: int, end: int):
    """Divide elapsed time into open weeks and weekends across offset changes."""
    while start < end:
        now = instant(start)
        week = calendar.interval(now, Timeframe.WEEK)
        if week:
            right = min(end, micros(week.end))
        else:
            following = calendar.interval(now + timedelta(days=3), Timeframe.WEEK)
            if following is None:
                raise ReadDenied
            right = min(end, micros(following.start))
        yield start, right, week is not None
        start = right


def _gaps(
    calendar: FxCalendar,
    months: tuple[MonthSlice, ...],
    span: Period,
    through: int,
    buckets: dict[int, tuple[int, int]],
    check: Callable[[], None],
) -> list[Gap]:
    """Find holes without consulting a subsequent quote or the whole-month report.

    At most the earliest and latest time in each five-minute bucket are
    needed. No two observations inside one bucket can exceed the threshold.
    """
    result = []
    points = iter(sorted(buckets.values()))
    pair = next(points, None)
    for left, right, opened in _sessions(calendar, span.start_us, min(span.end_us, through)):
        check()
        if not opened:
            result.append(Gap(Period(left, right), "SESSION_CLOSED"))
            continue
        cuts = {left, right}
        for month in months:
            if month.disposition != "imported" and month.period.overlaps(Period(left, right)):
                cuts.update((max(left, month.period.start_us), min(right, month.period.end_us)))
        start = left
        for end in sorted(cuts)[1:]:
            missing = next(
                (
                    m
                    for m in months
                    if m.disposition != "imported" and m.period.start_us <= start < m.period.end_us
                ),
                None,
            )
            if missing:
                reason = (
                    "APPROVED_EXCLUSION"
                    if missing.disposition == "approved-exclusion"
                    else "NO_OBSERVATIONS"
                )
                result.append(Gap(Period(start, end), reason))
            else:
                last = start
                while pair and pair[0] < end:
                    if pair[0] - last > _WIDTH:
                        result.append(Gap(Period(last, pair[0]), "NO_OBSERVATIONS"))
                    if pair[1] >= end:
                        # A short exclusion can split one five-minute bucket.
                        # Keep its last point for the next imported slice.
                        last = pair[0]
                        pair = (pair[1], pair[1])
                        break
                    last = pair[1]
                    pair = next(points, None)
                    if len(result) > MAX_ROWS:
                        raise MarketLimit
                if end - last > _WIDTH:
                    result.append(Gap(Period(last, end), "NO_OBSERVATIONS"))
            start = end
    return result


def _advance(view: MarketView, q: Selection, calendar: FxCalendar) -> Position:
    """Find the next in-session position, even in a file with reversed source times."""
    assert q.cursor is not None
    best = None
    start = max(q.period.start_us, q.cursor[0])
    if start >= q.period.end_us:
        raise NoNextQuote
    for tick in view.ticks(Period(start, q.period.end_us), None):
        if q.cursor < tick.position and (best is None or tick.position < best):
            if calendar.interval(instant(tick.position[0]), Timeframe.WEEK):
                best = tick.position
    if best is None:
        raise NoNextQuote
    return best


def replay(
    view: MarketView, q: Selection, calendar: FxCalendar, check: Callable[[], None]
) -> tuple[Position, tuple[Series, ...]]:
    """Build one bounded snapshot without exposing any input later than the cursor."""
    assert q.cursor is not None
    span = q.intervals(calendar)
    if span.end_us - span.start_us > 373 * 86_400_000_000:
        raise MarketLimit
    cursor = _advance(view, q, calendar) if q.advance else q.cursor
    completed: dict[tuple[Timeframe, int], Candle] = {}
    for clock, bar in view.finals(q.period, cursor, q.clocks):
        if bar.period.end_us > cursor[0] or bar.available > cursor:
            continue
        key = (clock, bar.period.start_us)
        interval = calendar.interval(instant(bar.period.start_us), clock)
        if (
            not interval
            or (micros(interval.start), micros(interval.end))
            != (bar.period.start_us, bar.period.end_us)
            or not bar.period.overlaps(q.period)
            or clock not in q.clocks
            or key in completed
            or not bar.final
            or bar.available[0] < bar.period.end_us
            or bar.count < 1
        ):
            raise ReadDenied
        completed[key] = bar
        if len(completed) > MAX_ROWS:
            raise MarketLimit
    developing: dict[tuple[Timeframe, int], tuple[Period, BarAccumulator]] = {}
    windows: dict[Timeframe, Period] = {}
    buckets: dict[int, tuple[int, int]] = {}
    for tick in view.contributions(span, cursor):
        at, seq = tick.position
        if tick.position > cursor or not span.start_us <= at < span.end_us:
            continue
        stamp = instant(at)
        position = ReplayCursor(stamp, seq)
        for clock in q.clocks:
            window = windows.get(clock)
            if not window or not window.start_us <= at < window.end_us:
                bounds = calendar.interval(stamp, clock)
                if bounds is None:
                    break
                window = windows[clock] = Period(micros(bounds.start), micros(bounds.end))
            key = (clock, window.start_us)
            if key in completed or not window.overlaps(q.period):
                continue
            if key not in developing:
                if len(developing) + len(completed) >= MAX_ROWS:
                    raise MarketLimit
                developing[key] = (window, BarAccumulator(position, position, {}))
            developing[key][1].observe(position, tick.bid, tick.ask, tick.count)
        else:
            if q.period.start_us <= at < q.period.end_us:
                first, last = buckets.get(at // _WIDTH, (at, at))
                buckets[at // _WIDTH] = (min(first, at), max(last, at))
    for key, (window, acc) in developing.items():
        completed[key] = Candle(
            window, (micros(acc.last.available_at), acc.last.sequence), False, acc.count, acc.prices
        )
    gaps = _gaps(calendar, view.months, q.period, cursor[0], buckets, check)
    if len(completed) + len(gaps) * len(q.clocks) > MAX_ROWS:
        raise MarketLimit
    partial = any(g.reason != "SESSION_CLOSED" for g in gaps)
    result = []
    for clock in q.clocks:
        check()
        bars = [v for (c, _), v in completed.items() if c == clock]
        coverage = "EMPTY" if not bars else "PARTIAL" if partial else "OBSERVED"
        rows: list[Candle | Gap] = [*bars, *gaps]
        rows.sort(key=lambda x: x.period.start_us)
        result.append(Series(clock, coverage, tuple(rows)))
    return cursor, tuple(result)
