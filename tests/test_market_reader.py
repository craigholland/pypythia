"""Check the replay cutoff, resource limits and snapshot bindings independently of transport."""

import hashlib
from dataclasses import replace
from unittest.mock import Mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_market_access import CALENDAR, DEVELOPMENT, END, HOUR, OPEN, REQUEST, SPLIT
from test_market_access import host as host

from backend.adapters.development_files import FileRecord
from backend.adapters.market_parquet import TICKS
from backend.adapters.market_store import _Partitions
from backend.domain.errors import ExposureFailure, MarketLimit, NoNextQuote, ReadDenied, StaleRead
from backend.domain.exposure import Period
from backend.domain.market_access import Permit
from backend.domain.market_replay import Candle, Gap, MarketView, MonthSlice, Offer, Tick, replay
from backend.domain.market_time import Timeframe
from backend.research_engine.market_reader import MarketReader, Result


def view(rows=(), finals=(), months=()):
    return MarketView(4, months, lambda *_: rows, lambda *_: finals)


def tick(at, seq, bid=101, ask=104):
    return Tick((at, seq), bid, ask, False, "0")


def run(data, selection=REQUEST):
    return replay(data, selection, CALENDAR, lambda: None)


def test_same_time_eligibility_late_delivery_and_reversed_source_order():
    query = replace(REQUEST, cursor=(OPEN, 1))
    current = tick(OPEN, 1)
    future = tick(OPEN, 2, 999, 1000)
    latest = tick(OPEN + 1, 0, 99, 105)
    history = view([latest, current, future])
    assert run(history, query) == run(view([current]), query)
    cursor, (hour,) = run(history, replace(query, advance=True))
    assert cursor == (OPEN, 2)
    (bar,) = hour.rows
    assert bar.available == cursor and bar.count == 2 and bar.prices["spread_close"] == 1
    assert bar.prices["ask_open"] == 104 and bar.prices["bid_high"] == 999
    q = replace(REQUEST, cursor=(OPEN + HOUR, 0))
    _, (series,) = run(history, q)
    developing = series.rows[0]
    assert developing.prices["ask_close"] == 105 and developing.prices["spread_high"] == 6
    assert not developing.final and developing.count == 3
    stored = replace(developing, available=(OPEN + HOUR, 1), final=True)
    delayed = view([latest, current, future], [(Timeframe.HOUR, stored)])
    assert run(delayed, q) == run(history, q)
    _, (ready,) = run(delayed, replace(q, cursor=stored.available))
    assert ready.rows[0] == stored


def test_no_hidden_future_gap_or_unrequested_advance():
    current = tick(OPEN, 1)
    request = replace(REQUEST, cursor=(OPEN + HOUR // 2, 0))
    _, (clock,) = run(view([current]), request)
    assert clock.coverage == "PARTIAL"
    assert clock.rows[1] == Gap(Period(OPEN, OPEN + HOUR // 2), "NO_OBSERVATIONS")
    assert run(view([current, tick(OPEN + HOUR - 1, 2)]), request) == run(view([current]), request)
    first = Result(4, request.cursor, (clock,)).page(0, 1)
    second = Result(4, request.cursor, (clock,)).page(1, 1)
    assert first.more and not second.more
    assert first.value.series[0].rows[0] == clock.rows[0]
    assert second.value.series[0].rows == (clock.rows[1],)
    assert first.value.series[0].coverage == second.value.series[0].coverage
    with pytest.raises(NoNextQuote):
        run(view([current]), replace(request, advance=True))


def test_closed_weekend_and_exclusion_are_distinct_and_clipped():
    close = OPEN + 120 * HOUR
    opening = close + 48 * HOUR
    request = replace(
        REQUEST, period=Period(close, opening + HOUR), cursor=(opening + HOUR // 2, 1)
    )
    excluded = MonthSlice(Period(opening, opening + HOUR), "approved-exclusion")
    _, (clock,) = run(view([tick(close, 1)], months=(excluded,)), request)
    assert clock.coverage == "EMPTY" and clock.rows == (
        Gap(Period(close, opening), "SESSION_CLOSED"),
        Gap(Period(opening, opening + HOUR // 2), "APPROVED_EXCLUSION"),
    )
    with pytest.raises(NoNextQuote):
        run(view([tick(close, 1)]), replace(request, cursor=(close, 0), advance=True))


@pytest.mark.parametrize("cached", [False, True])
def test_revoked_during_last_resolution_never_releases_results(host, cached):
    access, local, resolve, policy = host
    source = Mock(return_value=view([tick(OPEN, 0)]))
    reader = MarketReader(access, Mock(), source)
    if cached:
        reader.read(REQUEST, b"", Mock())
    resolve.reset_mock()

    def withdraw(*args):
        if resolve.call_count == 2:
            policy.return_value = None
        return DEVELOPMENT

    resolve.side_effect = withdraw
    with pytest.raises(ReadDenied):
        reader.read(replace(REQUEST, request_id="final"), b"", Mock())
    assert resolve.call_count == 2 and len(local.items) == 1 and source.call_count == 1
    assert bool(reader._cache) == cached


def test_weekly_request_with_failed_audit_cannot_reach_storage(host, monkeypatch):
    access, local, resolve, _ = host
    audit = Mock(side_effect=ExposureFailure)
    monkeypatch.setattr(local, "append", audit)
    open_view = Mock(return_value=view([tick(OPEN, 0)]))
    reader = MarketReader(access, Mock(), open_view)
    weekly = replace(REQUEST, clocks=(Timeframe.WEEK,))
    with pytest.raises(ReadDenied):
        reader.read(weekly, b"", Mock())
    audit.assert_called_once()
    assert audit.call_args.args[0].period == Period(OPEN, OPEN + 120 * HOUR)
    resolve.assert_not_called()
    open_view.assert_not_called()
    assert not reader._cache
    allowed = reader.read(REQUEST, b"", Mock())
    assert allowed.data.value.series[0].rows[0].count == 1
    open_view.assert_called_once()
    audit.assert_called_once()


def test_bounded_snapshot_and_cross_method_conflicts(host):
    access, _, _, policy = host
    offer = Offer(DEVELOPMENT, 4)
    catalog = Mock(
        return_value=(offer, replace(offer, scope=replace(DEVELOPMENT, version="b" * 64)))
    )
    reader = MarketReader(access, catalog, Mock())
    check = Mock()
    _, page = reader.list_datasets("catalog", 1, b"", check)
    assert page.continuation
    with pytest.raises(StaleRead):
        reader.read(replace(REQUEST, request_id="catalog"), b"", check)
    for identity, size, token in (
        ("another", 1, page.continuation),
        ("catalog", 2, page.continuation),
        ("catalog", 1, b"foreign"),
    ):
        with pytest.raises(StaleRead):
            reader.list_datasets(identity, size, token, check)
    policy.return_value = replace(SPLIT, revision="changed")
    with pytest.raises(StaleRead):
        reader.list_datasets("catalog", 1, page.continuation, check)
    policy.return_value = SPLIT
    for i in range(16):
        reader.list_datasets(str(i), 1, b"", check)
    with pytest.raises(StaleRead):
        reader.list_datasets("catalog", 1, page.continuation, check)
    assert len(access._catalogs) == 16


def test_cache_eviction_rechecks_and_exact_snapshot_recovery(host):
    access, local, _, policy = host
    source = Mock(return_value=view([tick(OPEN, 0)]))
    reader = MarketReader(access, Mock(), source)
    check = Mock()
    original = reader.read(REQUEST, b"", check)
    assert reader.read(REQUEST, b"", check) == original
    assert source.call_count == 1
    for i in range(33):
        q = replace(REQUEST, request_id=f"seek{i}", cursor=(OPEN + i, 0))
        assert reader.read(q, b"", check).data.cursor == q.cursor
    assert len(reader._cache) == 32 and source.call_count == 34
    assert reader.read(REQUEST, b"", check) == original and source.call_count == 35
    assert not local.items
    policy.return_value = replace(SPLIT, development=Period(OPEN, OPEN + 1))
    with pytest.raises(ReadDenied):
        reader.read(REQUEST, b"", check)
    assert len(local.items) == 1
    assert source.call_count == 35


@pytest.mark.parametrize("statistics", [False, True])
def test_nonmonotonic_groups_and_ties_keep_exact_rows(tmp_path, statistics):
    root = tmp_path / "Markets" / REQUEST.version / "development"
    root.mkdir(parents=True)
    path = root / "ticks-202401.parquet"
    positions = [1, 2, 5, 7, 2, 1, 8, 9]
    rows = [
        dict(
            available_us=OPEN + at,
            source_sequence=i,
            bid=10,
            ask=11,
            volume="0",
            exact_duplicate=False,
            source_sha256="b" * 64,
            source_row=i + 1,
            raw_timestamp="20240108 000000",
            fractional_digits=0,
        )
        for i, at in enumerate(positions)
    ]
    pq.write_table(
        pa.Table.from_pylist(rows, schema=TICKS),
        path,
        row_group_size=2,
        write_statistics=statistics,
    )
    file = FileRecord(
        REQUEST.version,
        REQUEST.instrument,
        "development",
        "development",
        REQUEST.period,
        path.name,
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    permit = Permit("desktop", "test", REQUEST, REQUEST.period, DEVELOPMENT)
    data = _Partitions(tmp_path, permit, (file,), lambda: None)
    span = Period(OPEN + 2, OPEN + 5)
    assert [row["source_sequence"] for row in data._rows("ticks", span, None)] == [1, 4]
    assert [t.position[1] for t in data.ticks(span, (OPEN + 2, 4))] == [1, 4]
    assert [t.position[1] for t in data.ticks(span, (OPEN + 2, 3))] == [1]
    assert list(data.ticks(Period(OPEN + 20, OPEN + 21), None)) == []


def test_batch_filter_keeps_straddling_bars_and_defers_finality(tmp_path, monkeypatch):
    permit = Permit("desktop", "test", REQUEST, REQUEST.period, DEVELOPMENT)
    data = _Partitions(tmp_path, permit, (), lambda: None)
    span = Period(OPEN + 2, OPEN + 5)
    batch = pa.record_batch(
        {
            "start_us": [OPEN + i for i in (0, 5, 1, 3, 0, 4)],
            "end_us": [OPEN + i for i in (2, 6, 3, 4, 7, 5)],
            "available_us": [OPEN + i for i in (2, 6, 3, 4, 7, 5)],
            "available_sequence": [0, 0, 0, 0, 0, 9],
            "timeframe": [Timeframe.HOUR.value] * 6,
            "quote_count": list(range(1, 7)),
        }
    )
    monkeypatch.setattr(data, "_batches", lambda *_: (batch.slice(0, 2), batch.slice(2)))
    assert [row["quote_count"] for row in data._rows("bars", span, None)] == [3, 4, 5, 6]
    clocks = (Timeframe.HOUR,)
    assert [c.count for _, c in data.finals(span, (OPEN + 5, 8), clocks)] == [3, 4]
    assert [c.count for _, c in data.finals(span, (OPEN + 5, 9), clocks)] == [3, 4, 6]


@pytest.mark.parametrize("kind, column", [("ticks", "available_us"), ("bars", "end_us")])
def test_batch_filter_rejects_null_boundaries(tmp_path, monkeypatch, kind, column):
    permit = Permit("desktop", "test", REQUEST, REQUEST.period, DEVELOPMENT)
    data = _Partitions(tmp_path, permit, (), lambda: None)
    batch = pa.record_batch({"start_us": [OPEN], column: [None]})
    monkeypatch.setattr(data, "_batches", lambda *_: (batch,))
    with pytest.raises(ReadDenied):
        list(data._rows(kind, REQUEST.period, None))


def test_excessive_ranges_and_invalid_final_rows_are_rejected():
    with pytest.raises(MarketLimit):
        run(view(), replace(REQUEST, period=Period(OPEN, END + HOUR * 24 * 375)))
    invalid = Candle(Period(OPEN, OPEN + 1), (OPEN + 1, 0), True, 1, {})
    with pytest.raises(ReadDenied):
        run(view(finals=[(Timeframe.HOUR, invalid)]))
