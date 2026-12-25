"""Reconcile the historical source clock with synthetic ZIPs, partitions and replay."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from test_corrections import approval, write_review
from test_market_archive import inventory
from test_market_publication import CALENDAR, PLAN, monthly, rows

from backend.adapters import market_catalog, market_store
from backend.domain.errors import InvalidReview
from backend.domain.exposure import Period
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Finding, Quarantine
from backend.domain.market_time import ARCHIVE_RULE, AVAILABILITY_RULE, SourceClock, micros
from backend.market_archive import _archive
from backend.market_data.corrections import load_ledger
from backend.market_data.histdata import Month, read_month
from backend.market_publication import _bounds
from tools import inspect_month


def utc(text):
    return datetime.fromisoformat(text + "Z")


def split(cutoff):
    marks = [
        micros(utc(s))
        for s in (
            "1999-01-01T00:00",
            cutoff,
            "2024-08-01T05:00",
            "2024-09-01T05:00",
            "2024-12-01T05:00",
        )
    ]
    return replace(
        PLAN, periods=tuple(Period(a, b) for a, b in zip(marks, marks[1:], strict=False))
    )


SUMMER = split("2024-07-15T17:00")
CLOCK = SourceClock(CALENDAR.new_york, SUMMER.periods[0])


@pytest.mark.parametrize(
    ("day", "before", "after", "expected", "elapsed"),
    [
        ("20060402", "015959", "030000", "2006-04-02T06:59:59", 1),
        ("20061029", "005959", "020000", "2006-10-29T04:59:59", 7201),
        ("20070311", "015959", "030000", "2007-03-11T06:59:59", 1),
        ("20071104", "005959", "020000", "2007-11-04T04:59:59", 7201),
    ],
)
def test_elapsed_time_and_order_across_historical_changes(
    tmp_path, day, before, after, expected, elapsed
):
    first = f"{day} {before}123,1,2,0\n"
    last = f"{day} {after}123,1,2,0\n"
    original = monthly(tmp_path, day[:6], last + first + first)
    (item,) = inventory(tmp_path, [original])
    result = read_month(item.path, CALENDAR, clock=CLOCK)
    assert isinstance(result, Month)
    quality = result.quality
    assert quality.availability == ARCHIVE_RULE
    assert quality.decoded_sha256 == original.quality.decoded_sha256
    assert quality.timestamp_reversals == 1
    coverage = quality.coverage
    assert coverage.first_utc == utc(expected + ".123")
    assert coverage.last_utc - coverage.first_utc == timedelta(seconds=elapsed)
    assert coverage.identical_duplicates == coverage.tied_groups == 1
    assert coverage.outside_session == 3
    assert sum((g.closed for g in coverage.gaps), timedelta()) == timedelta(
        seconds=elapsed if elapsed > 1 else 0
    )
    a, b, c = result.rows(7)
    assert a.position.available_at == coverage.last_utc
    assert b.position.available_at == c.position.available_at == coverage.first_utc
    assert c.exact_duplicate and c.fractional_digits == 3 and c.position.sequence == 9
    with pytest.raises(ValueError, match="Changed"):
        replace(result, clock=original.clock).verify_snapshot()


@pytest.mark.parametrize(
    "stamp", ["20060402 023000", "20061029 010000", "20240310 020000", "20231105 015959"]
)
def test_unresolvable_labels_are_never_excludable(tmp_path, stamp):
    legacy = monthly(tmp_path, stamp[:6], f"{stamp},1,2,0\n")
    (item,) = inventory(tmp_path, [legacy])
    fault = read_month(item.path, CALENDAR, clock=CLOCK)
    assert isinstance(fault, Quarantine)
    assert fault.reason == "source-clock" and fault.finding == Finding.IMPORTER_DEFECT
    with pytest.raises(ValueError):
        fault.confirm_vendor_defect(item.sha256)


def test_offsets_on_both_sides_of_source_month_and_summer_start():
    for month, begin, end in [
        ("200603", "2006-03-01T05:00", "2006-04-01T05:00"),
        ("200703", "2007-03-01T05:00", "2007-04-01T04:00"),
        ("200711", "2007-11-01T04:00", "2007-12-01T05:00"),
        ("202407", "2024-07-01T04:00", "2024-08-01T05:00"),
        ("202408", "2024-08-01T05:00", "2024-09-01T05:00"),
    ]:
        assert _bounds(month, CLOCK) == (micros(utc(begin)), micros(utc(end)))
    start = micros(utc("2024-07-01T05:00"))
    clock = replace(CLOCK, development=Period(start, SUMMER.periods[0].end_us))
    assert _bounds("202407", clock)[0] == micros(utc("2024-07-01T04:00"))
    with pytest.raises(ValueError, match="boundary"):
        clock.instant(datetime(2024, 7, 1, 0, 30))


def test_publication_persists_utc_ticks_bars_and_the_approved_split(tmp_path):
    first = monthly(
        tmp_path, "202406", "20240628 165959,1,2,0\n20240628 170000,2,3,0\n20240630 235959,1,3,0\n"
    )
    second = monthly(
        tmp_path, "202407", "20240701 000000,1,2,0\n20240715 115959,3,4,0\n20240715 120000,4,5,0\n"
    )
    items = inventory(tmp_path, [first, second])
    for workers in (1, 2):
        folder = tmp_path / str(workers)
        folder.mkdir()
        raw = _archive(folder, SUMMER, items, workers)
        (folder / "manifest.json").write_bytes(raw)
        market_catalog._verify(folder, raw)
    assert raw == (tmp_path / "1" / "manifest.json").read_bytes()
    meta = json.loads(raw)
    assert meta["availability"] == ARCHIVE_RULE and meta["calendar"] == CALENDAR.identity
    a, b = meta["months"]
    assert a["end_us"] == b["start_us"] == micros(utc("2024-07-01T04:00"))
    assert a["quality"]["coverage"]["outside_session"] == 1 and b["prior_gap"] is None
    ticks = rows(folder, meta, "development", "ticks")
    assert [t["available_us"] for t in ticks] == [
        micros(utc(s))
        for s in (
            "2024-06-28T20:59:59",
            "2024-06-28T21:00",
            "2024-07-01T03:59:59",
            "2024-07-01T04:00",
            "2024-07-15T15:59:59",
        )
    ]
    assert [t["source_sequence"] for t in ticks] == list(range(5))
    assert ticks[1]["raw_timestamp"] == "20240628 170000"
    bars = rows(folder, meta, "development", "bars")
    (close,) = [
        bar
        for bar in bars
        if bar["timeframe"] == "5m" and bar["end_us"] == ticks[1]["available_us"]
    ]
    assert close["quote_count"] == 1 and close["bid_close"] == 10000
    assert any(bar["timeframe"] == "4H" and bar["quote_count"] == 2 for bar in bars)
    (validation,) = rows(folder, meta, "validation", "ticks")
    assert validation["available_us"] == SUMMER.periods[1].start_us
    assert validation["source_sequence"] == 5


def test_legacy_and_new_catalog_identities_are_distinct(tmp_path):
    items = inventory(tmp_path, [monthly(tmp_path, "202401", "20240102 000000,1,2,0\n")])
    meta = json.loads(_archive(tmp_path, SUMMER, items, 1))
    policy = ReadPolicy(SUMMER.revision, *SUMMER.periods)

    def offer(kind, rule):
        meta["months"][0]["quality"]["availability"] = rule
        raw = json.dumps(meta | dict(kind=kind, availability=rule)).encode()
        row = hashlib.sha256(raw).hexdigest(), SUMMER.instrument, SUMMER.revision, raw
        return market_store._offer(row, policy, CALENDAR.identity)

    for rule in (ARCHIVE_RULE, AVAILABILITY_RULE):
        item, _ = offer("histdata-fx", rule)
        assert item.scope.availability == rule
    assert offer("synthetic-fx", ARCHIVE_RULE) is None
    assert offer("histdata-fx", "unknown") is None


def test_utc_corrections_in_the_repeated_hour_keep_distinct_instants(tmp_path):
    original = monthly(tmp_path, "202311", "20231105 003000,1,2,0\n20231105 023000,1,2,0\n")
    (item,) = inventory(tmp_path, [original])
    instants = ["2023-11-05T06:30:00Z", "2023-11-05T05:30:00Z"]
    write_review(
        tmp_path,
        *(
            approval(item, i) | dict(verified_bid="", verified_ask="", verified_stamp_utc=t)
            for i, t in enumerate(instants, 1)
        ),
    )
    meta = json.loads(_archive(tmp_path, SUMMER, [item], 1, tmp_path))
    ticks = rows(tmp_path, meta, "development", "ticks")
    assert [t["available_us"] for t in ticks] == [
        micros(datetime.fromisoformat(t)) for t in instants
    ]
    quality = meta["months"][0]["quality"]
    assert quality["timestamp_reversals"] == 1 and quality["coverage"]["tied_groups"] == 0


def test_winter_boundary_and_later_summer_labels_retain_their_assignment():
    plan = split("2024-01-07T22:00")
    clock = SourceClock(CALENDAR.new_york, plan.periods[0])
    for stamp, expected, period in [
        ("2024-01-07T16:59:59.999", "2024-01-07T21:59:59.999", "development"),
        ("2024-01-07T17:00", "2024-01-07T22:00", "validation"),
        ("2024-07-12T12:00", "2024-07-12T17:00", "validation"),
        ("2024-08-12T12:00", "2024-08-12T17:00", "protected-1"),
        ("2024-09-12T12:00", "2024-09-12T17:00", "protected-2"),
    ]:
        instant = clock.instant(datetime.fromisoformat(stamp))
        assert instant == utc(expected) and plan.classify(micros(instant)) == period


@pytest.mark.parametrize("stamp", ["2024-07-01T04:00:01.123Z", "2024-07-15T16:59:59Z"])
def test_absolute_corrections_and_standalone_inspection(tmp_path, stamp, capsys):
    original = monthly(tmp_path, "202407", "20240701 040000123,1,2,0\n")
    (item,) = inventory(tmp_path, [original])
    review = approval(item) | dict(verified_bid="", verified_ask="", verified_stamp_utc=stamp)
    write_review(tmp_path, review)
    args = [
        str(item.path),
        "--patch-dir",
        str(tmp_path),
        "--development-us",
        str(SUMMER.periods[0].start_us),
        str(SUMMER.periods[0].end_us),
    ]
    assert inspect_month.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["availability"] == ARCHIVE_RULE
    assert datetime.fromisoformat(report["coverage"]["first_utc"]) == datetime.fromisoformat(stamp)
    raw = _archive(tmp_path, SUMMER, [item], 1, tmp_path)
    (tick,) = rows(tmp_path, json.loads(raw), "development", "ticks")
    assert tick["available_us"] == micros(datetime.fromisoformat(stamp))
    assert tick["raw_timestamp"] == "20240701 040000123" and tick["source_row"] == 1
    write_review(tmp_path, review | dict(verified_stamp_utc="2024-07-01T03:59:59Z"))
    with pytest.raises(InvalidReview):
        load_ledger(tmp_path)
    write_review(tmp_path, review | dict(verified_stamp_utc="2024-07-15T17:00:00Z"))
    assert isinstance(
        read_month(item.path, CALENDAR, ledger=load_ledger(tmp_path), clock=CLOCK), Quarantine
    )
