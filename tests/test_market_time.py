"""Synthetic boundaries for the market time contract, without a running backend."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
import tzdata

from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.market_time import (
    AVAILABILITY_RULE,
    SESSION_RULE,
    BarInterval,
    FxCalendar,
    ReplayCursor,
    SourceTime,
    Timeframe,
)


@pytest.fixture(scope="module")
def calendar():
    return load_fx_calendar()


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text + "+00:00")


def test_identity_records_the_rules_and_the_data_used(calendar):
    assert calendar.identity == f"{SESSION_RULE}/{tzdata.IANA_VERSION}"
    assert calendar.identity != FxCalendar(calendar.new_york, "changed").identity
    assert AVAILABILITY_RULE == "histdata-recorded-time-v1"


@pytest.mark.parametrize("month", [1, 7])
def test_source_is_fixed_even_in_summer(month):
    local = datetime(2024, month, 31, 22, 15, 33, 123000)
    source = SourceTime(local, 3)
    assert source.position(8) == ReplayCursor(
        datetime(2024, month + 1, 1, 3, 15, 33, 123000, UTC), 8
    )
    assert (source.recorded, source.fractional_digits) == (local, 3)


def test_ties_include_the_selected_row_even_when_the_prices_are_identical():
    source = SourceTime(datetime(2024, 1, 2, 4, 17, 33), 0)
    rows = [(source.position(n), price) for n, price in enumerate([17, 17, 99])]
    cursor = ReplayCursor(utc("2024-01-02 09:17:33"), 1)
    assert [price for pos, price in rows if pos <= cursor] == [17, 17]
    assert rows[-1][0].available_at == rows[0][0].available_at
    assert rows[-1][0] > cursor
    assert source != SourceTime(source.recorded, 3)


@pytest.mark.parametrize("digits", [-1, 7, True, 1.5])
def test_reject_invalid_precision(digits):
    with pytest.raises(ValueError, match="precision"):
        SourceTime(datetime(2024, 1, 1), digits)


def test_reject_mismatched_clocks_or_fraction(calendar):
    stamp = utc("2024-01-03 21:00")
    with pytest.raises(ValueError, match="offset"):
        SourceTime(stamp, 0)
    with pytest.raises(ValueError, match="precision"):
        SourceTime(datetime(2024, 1, 1, microsecond=1), 3)
    with pytest.raises(ValueError, match="UTC"):
        ReplayCursor(stamp.replace(tzinfo=None), 0)
    with pytest.raises(ValueError, match="UTC"):
        calendar.interval(stamp.astimezone(timezone(timedelta(hours=-5))), Timeframe.DAY)
    with pytest.raises(ValueError, match="timeframe"):
        calendar.interval(stamp, "1M")
    with pytest.raises(ValueError, match="nonempty"):
        BarInterval(stamp, stamp)


@pytest.mark.parametrize("sequence", [-1, 1.5, True])
def test_cursor_rejects_ambiguous_row_positions(sequence):
    with pytest.raises(ValueError, match="sequence"):
        ReplayCursor(utc("2024-01-01 12:00"), sequence)


@pytest.mark.parametrize(
    ("friday", "sunday", "next_friday"),
    [
        ("2024-03-08 22:00", "2024-03-10 21:00", "2024-03-15 21:00"),
        ("2024-11-01 21:00", "2024-11-03 22:00", "2024-11-08 22:00"),
    ],
)
def test_weekend_and_both_dst_changes(calendar, friday, sunday, next_friday):
    close, opening = utc(friday), utc(sunday)
    tick = timedelta(microseconds=1)
    for frame in Timeframe:
        assert calendar.interval(close - tick, frame).end == close
        assert calendar.interval(close, frame) is None
        assert calendar.interval(opening - tick, frame) is None
        assert calendar.interval(opening, frame).start == opening
    assert calendar.interval(opening, Timeframe.WEEK) == BarInterval(opening, utc(next_friday))


@pytest.mark.parametrize(
    ("frame", "left", "right"),
    [
        ("1W", "2024-01-28 22:00", "2024-02-02 22:00"),
        ("1D", "2024-01-31 22:00", "2024-02-01 22:00"),
        ("4H", "2024-01-31 22:00", "2024-02-01 02:00"),
        ("1H", "2024-02-01 01:00", "2024-02-01 02:00"),
        ("15m", "2024-02-01 01:45", "2024-02-01 02:00"),
        ("5m", "2024-02-01 01:55", "2024-02-01 02:00"),
    ],
)
def test_half_open_month_rollover(calendar, frame, left, right):
    tf = Timeframe(frame)
    bar = BarInterval(utc(left), utc(right))
    assert calendar.interval(utc("2024-02-01 01:59:59.999999"), tf) == bar
    assert calendar.interval(bar.start, tf) == bar
    following = calendar.interval(bar.end, tf)
    if tf == Timeframe.WEEK:
        assert following is None
    else:
        assert following.start == bar.end


def test_final_bar_waits_for_close_and_delivery_sequence():
    start = utc("2024-02-01 12:00")
    close = start + timedelta(minutes=5)
    bar = BarInterval(start, close)
    early = ReplayCursor(start, 0)
    boundary = ReplayCursor(close, 1)
    late = ReplayCursor(close + timedelta(seconds=5), 3)
    assert not bar.final_available(early, early)
    assert bar.final_available(boundary, early)
    assert not bar.final_available(boundary, late)
    assert not bar.final_available(ReplayCursor(late.available_at, 2), late)
    assert bar.final_available(late, late)
