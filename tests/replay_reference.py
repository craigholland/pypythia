"""Tiny synthetic reference. Uses only the wire schema and explicit UTC session fixtures."""

from datetime import datetime, timedelta

from pythia_api.v1 import market_pb2 as pb

SECOND = 1_000_000
MINUTE = 60 * SECOND
DAY = 1440 * MINUTE
WIDTHS = {
    pb.WEEK_1: 5 * DAY,
    pb.DAY_1: DAY,
    pb.HOUR_4: 240 * MINUTE,
    pb.HOUR_1: 60 * MINUTE,
    pb.MINUTE_15: 15 * MINUTE,
    pb.MINUTE_5: 5 * MINUTE,
}


def utc(value):
    return (datetime.fromisoformat(value) - datetime(1970, 1, 1)) // timedelta(microseconds=1)


def span(start, end):
    return pb.MarketRange(start_utc_us=start, end_utc_us=end)


def position(at, seq):
    return pb.MarketCursor(available_utc_us=at, source_sequence=seq)


def ohlc(values):
    return pb.MarketOhlc(open=values[0], high=max(values), low=min(values), close=values[-1])


def holes(bounds, weeks, ticks, until):
    left, right = bounds.start_utc_us, min(until, bounds.end_utc_us)
    if right <= left:
        return
    edges = {left, right}
    for opening in weeks:
        edges.update(t for t in (opening, opening + 5 * DAY) if left < t < right)
    for a, b in zip(sorted(edges), sorted(edges)[1:], strict=False):
        if not any(w <= a < w + 5 * DAY for w in weeks):
            yield a, b, "SESSION_CLOSED"
        else:
            stamps = sorted({a, b} | {t for t, *_ in ticks if a <= t < b})
            for x, y in zip(stamps, stamps[1:], strict=False):
                if y - x > 5 * MINUTE:
                    yield x, y, "NO_OBSERVATIONS"


def expected(request, ticks, weeks, *, delays=None):
    """Recompute every field without a stored candle, importer, calendar or replay helper."""
    q = request.query
    start, end = q.range.start_utc_us, q.range.end_utc_us
    cursor = (q.cursor.available_utc_us, q.cursor.source_sequence)
    ordered = sorted(
        (t, i, bid, ask, w)
        for i, (t, bid, ask) in enumerate(ticks)
        for w in weeks
        if w <= t < w + 5 * DAY
    )
    if q.advance_one_quote:
        cursor = next(row[:2] for row in ordered if start <= row[0] < end and row[:2] > cursor)
    visible = [row for row in ordered if row[:2] <= cursor]
    gaps = list(holes(q.range, weeks, visible, cursor[0]))
    result = pb.BarPage(
        query=q,
        cursor=position(*cursor),
        price_scale=0,
        page=pb.MarketPage(request=request.page, policy_revision=q.policy_revision),
    )
    for clock, width in WIDTHS.items():
        buckets = {}
        for t, seq, bid, ask, week in visible:
            opening = week + ((t - week) // width) * width
            if opening < end and opening + width > start:
                buckets.setdefault(opening, []).append(((t, seq), bid, ask, ask - bid))
        coverage = "PARTIAL" if any(r != "SESSION_CLOSED" for _, _, r in gaps) else "OBSERVED"
        series = result.series.add(timeframe=clock, coverage=coverage if buckets else "EMPTY")
        for opening, rows in buckets.items():
            close = opening + width
            ready = (delays or {}).get((clock, opening), (close, 0))
            final = ready <= cursor
            series.bars.add(
                interval=span(opening, close),
                available=position(*(ready if final else rows[-1][0])),
                status="FINAL" if final else "DEVELOPING",
                quote_count=len(rows),
                bid=ohlc([r[1] for r in rows]),
                ask=ohlc([r[2] for r in rows]),
                spread=ohlc([r[3] for r in rows]),
            )
        for a, b, reason in gaps:
            series.gaps.add(range=span(a, b), reason=reason, known_at=position(b, 0))
    return result
