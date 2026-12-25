"""Differential checks for the authorized Arrow projection against every source tick."""

from dataclasses import replace
from datetime import datetime
from random import Random

import pyarrow as pa
import pytest
from test_market_access import CALENDAR, HOUR, OPEN, REQUEST
from test_market_reader import run, tick, view

from backend.adapters.market_projection import contributions
from backend.domain.errors import ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_time import Timeframe, micros

MINUTE = 60_000_000


def batch(rows):
    return pa.record_batch(
        {
            "available_us": pa.array([t.position[0] for t in rows], type=pa.int64()),
            "source_sequence": pa.array([t.position[1] for t in rows], type=pa.uint64()),
            "bid": pa.array([t.bid for t in rows], type=pa.int64()),
            "ask": pa.array([t.ask for t in rows], type=pa.int64()),
        }
    )


@pytest.mark.parametrize("width", [7, 253, 2048])
def test_uneven_batches_reversals_ties_and_partial_edges(width):
    random = Random(40)
    seq = 2**64 - 6000
    rows = []
    for i in range(4213):
        stamp = (
            OPEN
            + random.choice([-1, 0, 1, 2, 10, 11, 20]) * MINUTE
            + random.randrange(0, 60) * 1_000_000
        )
        bid = 2**55 + random.randint(1, 11)
        rows.append(tick(stamp, seq + i, bid, bid + random.randint(0, 8)))
    rows.extend(
        [tick(OPEN + 12 * MINUTE, seq + 4213, 1, 2**62), tick(OPEN + 22 * MINUTE, seq + 4214, 1, 2)]
    )
    data = view(rows)
    blocks = [batch(rows[i : i + width]) for i in range(0, len(rows), width)]
    for start, end in ((OPEN, OPEN + HOUR), (OPEN + MINUTE + 123, OPEN + 20 * MINUTE + 123)):
        window = Period(start, end)

        def reduced(span, cursor, window=window):
            for b in blocks:
                yield from contributions(b, span, window, cursor)

        projected = replace(data, projection=reduced)
        for at, n in (
            (OPEN, 0),
            (OPEN + 2 * MINUTE, seq + 251),
            (OPEN + 12 * MINUTE, seq + 4212),
            (OPEN + 12 * MINUTE, seq + 4213),
            (end, 2**64 - 1),
        ):
            selection = replace(REQUEST, period=window, clocks=tuple(Timeframe), cursor=(at, n))
            assert run(data, selection) == run(projected, selection)
        if width > 8:
            retained = list(reduced(selection.intervals(CALENDAR), selection.cursor))
            assert len(retained) < len(rows) // 2
            assert sum(r.count for r in retained) == sum(OPEN <= r.position[0] <= end for r in rows)


def test_same_second_extrema_and_exact_repeats_across_unordered_batches():
    prices = [(100, 104), (87, 98), (92, 92), (111, 114), (103, 115), (90, 109), (105, 106)]
    prices.extend([(101, 104)] * 250)
    prices.append((2, 2**62))
    rows = [tick(OPEN, i, b, a) for i, (b, a) in enumerate(prices)]
    data = view(rows)

    def reduced(span, cursor):
        for subset in (rows[20:], rows[:20]):
            yield from contributions(batch(subset), span, REQUEST.period, cursor)

    for n in (0, 15, 20, len(rows) - 2, len(rows) - 1):
        selection = replace(REQUEST, clocks=tuple(Timeframe), cursor=(OPEN, n))
        actual = run(replace(data, projection=reduced), selection)
        assert actual == run(data, selection)
        assert all(s.rows[0].count == n + 1 for s in actual[1])


@pytest.mark.parametrize("week", ["2024-03-10T21:00:00Z", "2024-11-03T22:00:00Z"])
def test_earlier_hours_preserve_every_visible_clock_across_sessions(week):
    start = micros(datetime.fromisoformat(week))
    rng = Random(90)
    rows = []
    for minute in range(0, 55 * 60):
        bid = rng.randrange(100, 200)
        rows.append(tick(start + minute * MINUTE, minute, bid, bid + rng.randrange(10)))
    rng.shuffle(rows)
    raw = view(rows)
    blocks = [batch(rows[i : i + 1703]) for i in range(0, len(rows), 1703)]
    for offset in (24 * HOUR, 28 * HOUR + 17 * MINUTE + 1, 53 * HOUR + 59 * MINUTE):
        left = start + offset
        window = Period(left, left + HOUR)

        def projected(span, cursor, window=window):
            for b in blocks:
                yield from contributions(b, span, window, cursor)

        for cutoff in (left, left + 4 * MINUTE, left + HOUR - 1):
            query = replace(
                REQUEST, period=window, clocks=tuple(Timeframe), cursor=(cutoff, 2**64 - 1)
            )
            assert run(replace(raw, projection=projected), query) == run(raw, query)
        retained = list(projected(query.intervals(CALENDAR), query.cursor))
        assert len(retained) < len(rows) // 2


def test_historical_points_and_invalid_columns():
    observations = [tick(-100 + i, i) for i in range(20)]
    window = Period(-200, 0)
    result = list(contributions(batch(observations), window, window, (-1, 0)))
    assert [x.position for x in result] == [x.position for x in observations]
    bad = batch([replace(observations[0], bid=None)])
    with pytest.raises(ReadDenied):
        list(contributions(bad, window, window, (-1, 0)))
