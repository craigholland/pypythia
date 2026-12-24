"""Build exact bid, ask and per-observation spread bars within approved periods."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backend.domain.exposure import INSTRUMENTS, Period
from backend.domain.market_quotes import GAP_THRESHOLD, Quote
from backend.domain.market_time import BarInterval, FxCalendar, ReplayCursor, Timeframe

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)
PERIOD_IDS = ("development", "validation", "protected-1", "protected-2")


def micros(instant: datetime) -> int:
    """Convert a normalized instant to signed UTC microseconds without floating point."""
    if instant.tzinfo is not UTC:
        raise ValueError("Expected UTC")
    return (instant - _EPOCH) // _US


def scaled(value: Decimal, scale: int) -> int:
    """Reject imprecise or out-of-range conversions regardless of Decimal context."""
    numerator, denominator = value.as_integer_ratio()
    units, remainder = divmod(numerator * 10**scale, denominator)
    if remainder or not 0 < units < 2**63:
        raise ValueError("Price cannot be represented at the declared scale")
    return units


@dataclass(frozen=True)
class Publication:
    """An explicitly chosen common split and scale, independent of observed prices."""

    instrument: str
    revision: str
    periods: tuple[Period, Period, Period, Period]
    price_scale: int

    def __post_init__(self):
        """Require distinct, chronological assignments. Unassigned dates remain forbidden."""
        if (
            self.instrument not in INSTRUMENTS
            or not self.revision.strip()
            or not self.revision.isprintable()
            or len(self.revision.encode()) > 128
            or type(self.price_scale) is not int
            or not 0 <= self.price_scale <= 18
            or type(self.periods) is not tuple
            or len(self.periods) != 4
            or any(
                a.end_us > b.start_us for a, b in zip(self.periods, self.periods[1:], strict=False)
            )
        ):
            raise ValueError("Invalid publication settings")

    def classify(self, at: int) -> str:
        """Return one period for a tick or block the entire publication."""
        for name, period in zip(PERIOD_IDS, self.periods, strict=True):
            if period.start_us <= at < period.end_us:
                return name
        raise ValueError("Unassigned observation")


@dataclass
class BarAccumulator:
    """Preserve both extrema and replay order even when the source clock goes backwards."""

    first: ReplayCursor
    last: ReplayCursor
    prices: dict[str, int]
    count: int = 0

    def observe(self, position: ReplayCursor, bid: int, ask: int, count: int = 1) -> None:
        """Update extrema from an actual pair, accounting for any interior observations."""
        if count < 1:
            raise ValueError("Expected a positive observation count")
        for name, value in (("bid", bid), ("ask", ask), ("spread", ask - bid)):
            if position <= self.first:
                self.prices[name + "_open"] = value
            if position >= self.last:
                self.prices[name + "_close"] = value
            self.prices[name + "_high"] = max(value, self.prices.get(name + "_high", value))
            self.prices[name + "_low"] = min(value, self.prices.get(name + "_low", value))
        self.first = min(self.first, position)
        self.last = max(self.last, position)
        self.count += count

    def extend(self, later: BarAccumulator) -> None:
        """Combine non-overlapping source months, preserving simultaneous spread extrema."""
        if later.first <= self.last:
            raise ValueError("Overlapping monthly observations")
        for name in ("bid", "ask", "spread"):
            low, high, close = (f"{name}_{field}" for field in ("low", "high", "close"))
            self.prices[low] = min(self.prices[low], later.prices[low])
            self.prices[high] = max(self.prices[high], later.prices[high])
            self.prices[close] = later.prices[close]
        self.last = later.last
        self.count += later.count


type MonthlyBars = dict[tuple[str, Timeframe, int, int], BarAccumulator]


class CompletedBars:
    """Keep a source month and its unfinished cross-month intervals in memory."""

    def __init__(self, plan: Publication, calendar: FxCalendar, begin: int):
        """Start at the first surveyed source boundary, irrespective of the first observed tick."""
        self.calendar = calendar
        self.plan = plan
        self.begin = begin
        self._current: dict[Timeframe, BarInterval] = {}
        self._bars: MonthlyBars = {}

    def take_month(self) -> MonthlyBars:
        """Transfer a month's accumulators without serializing calendar rules or source ticks."""
        partials, self._bars = self._bars, {}
        return partials

    def extend(self, partials: MonthlyBars) -> None:
        """Join candles spanning the source boundary before evaluating readiness and gaps."""
        for key, partial in partials.items():
            if key in self._bars:
                self._bars[key].extend(partial)
            else:
                self._bars[key] = partial

    def observe(self, quote: Quote, period_id: str, bid: int, ask: int) -> None:
        """Retain outside-session ticks only in the tick stream. Never split a candle."""
        at = quote.position.available_at
        period = self.plan.periods[PERIOD_IDS.index(period_id)]
        for clock in Timeframe:
            window = self._current.get(clock)
            if not window or not window.start <= at < window.end:
                window = self.calendar.interval(at, clock)
                if window is None:
                    return
                self._current[clock] = window
            start, end = micros(window.start), micros(window.end)
            if start < max(self.begin, period.start_us) or end > period.end_us:
                continue
            key = (period_id, clock, start, end)
            bar = self._bars.get(key)
            if bar is None:
                bar = self._bars[key] = BarAccumulator(quote.position, quote.position, {})
            bar.observe(quote.position, bid, ask)

    def finish(self, through: int, holes: list[Period]):
        """Emit closed intervals in stable order after every contributing month is known.

        Gaps are inspection evidence. Only a gap known by the close can
        mark the stored bar partial. Developing views need their own check.
        """
        for key in sorted(self._bars):
            period, clock, start, end = key
            if end > through:
                continue
            bar = self._bars.pop(key)
            first = micros(bar.first.available_at)
            last = micros(bar.last.available_at)
            threshold = GAP_THRESHOLD // _US
            # Do not consult an adjacent period or a future quote to classify
            # the edges. Only internal holes and elapsed open time count.
            partial = (
                first - start > threshold
                or end - last > threshold
                or any(first <= h.start_us and h.end_us <= last for h in holes)
            )
            yield (
                period,
                dict(
                    timeframe=clock.value,
                    start_us=start,
                    end_us=end,
                    available_us=end,
                    available_sequence=0,
                    first_us=first,
                    last_us=last,
                    quote_count=bar.count,
                    coverage="partial" if partial else "observed",
                    **bar.prices,
                ),
            )
