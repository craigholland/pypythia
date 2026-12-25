"""Synthetic projection of six bounded reads. No storage, credentials or price files."""

from datetime import UTC, datetime, timedelta

from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.market_time import BarInterval, Timeframe

OPEN = datetime(2024, 1, 7, 22, tzinfo=UTC)
CALENDAR = load_fx_calendar()


def history(clock: Timeframe) -> list[BarInterval]:
    """Return the last 96 trading slots, skipping scheduled closures."""
    at = OPEN - timedelta(microseconds=1)
    slots: list[BarInterval] = []
    while len(slots) < 96:
        interval = CALENDAR.interval(at, clock)
        if interval is None:
            at -= timedelta(hours=1)
        else:
            slots.append(interval)
            at = interval.start - timedelta(microseconds=1)
    return slots[::-1]


def quote(i: int) -> tuple[int, int]:
    """Generate two integer sides with a varying spread."""
    bid = 108000 + (i // 4 * 7) % 113 + (0, 6, -4, 2)[i % 4]
    return bid, bid + (1, 3, 5, 2)[i % 4]


def candle(interval: BarInterval, quotes: list[tuple[int, int]], now: datetime) -> dict:
    """Project signed decimal strings from eligible quotes only, including per-tick spread."""
    result: dict = {"time": int(interval.start.timestamp())}
    if not quotes:
        return result | {"status": "GAP"}
    sides = [(b, a, a - b) for b, a in quotes]
    for name, values in zip(("bid", "ask", "spread"), zip(*sides, strict=True), strict=True):
        result[name] = list(map(str, (values[0], max(values), min(values), values[-1])))
    return result | {"status": "FINAL" if interval.end <= now else "DEVELOPING"}


def fixture() -> dict:
    """Build one shared synthetic history and a tied, ordered stream of six-clock updates."""
    slots = {clock: history(clock) for clock in Timeframe}
    hole = slots[Timeframe.FIVE_MINUTES][-19]
    times = sorted({s.start for clock in slots.values() for s in clock} - {hole.start})
    ticks = [(t, quote(i * 4 + j)) for i, t in enumerate(times) for j in range(4)]
    initial = {
        clock: [
            candle(slot, [q for t, q in ticks if slot.start <= t < slot.end], OPEN)
            for slot in series
        ]
        for clock, series in slots.items()
    }
    frames = []
    active: dict[Timeframe, list[tuple[int, int]]] = {clock: [] for clock in Timeframe}
    previous = OPEN
    for i in range(110):
        now = OPEN + timedelta(seconds=i // 2 * 6)
        updates = {}
        for clock, quotes in active.items():
            span = CALENDAR.interval(now, clock)
            assert span is not None
            changed = []
            if quotes and span.start > previous:
                closed = CALENDAR.interval(previous, clock)
                assert closed is not None
                changed.append(candle(closed, quotes, now))
                quotes.clear()
            quotes.append(quote(i))
            changed.append(candle(span, quotes, now))
            updates[clock] = changed
        cursor = {
            "availableUtcUs": str(int(now.timestamp()) * 10**6),
            "sourceSequence": str(2**53 + i),
        }
        frames.append({"cursor": cursor, "updates": updates})
        previous = now
    return {
        "version": "synthetic-v1",
        "instrument": "EURUSD",
        "priceScale": 5,
        "history": initial,
        "frames": frames,
    }
