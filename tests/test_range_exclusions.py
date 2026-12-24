"""Only the exact reviewed physical block may be withheld from a generated source."""

import csv
import hashlib
import json
import os
from dataclasses import asdict, replace

import pytest
from test_corrections import approval, publish, write_review
from test_live import cleanup, cli
from test_live_backup import media as media
from test_live_market_reader import bars
from test_live_storage import DB, manage
from test_market_archive import inventory
from test_market_publication import CALENDAR, PLAN, at, rows, sources
from test_side_order import CLOCK, decision, fixture, write_sides

from backend import market_archive
from backend.adapters import runtime
from backend.adapters.market_store import _slices
from backend.adapters.rpc import channel, metadata
from backend.domain.errors import InvalidReview
from backend.domain.exposure import Period
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Finding, Quarantine
from backend.domain.market_replay import MonthSlice
from backend.exposure import maintain
from backend.market_data.corrections import load_ledger, load_sides
from backend.market_data.exclusions import load_ranges
from backend.market_data.histdata import Month, read_month
from backend.market_publication import Absence
from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as api
from tools import inspect_month

FIRST = "20240131 235051,1.2004,1.2000,0\n"
LAST = "20240131 235310,1.3003,1.3000,0\n"
BAD = "20240131 235100000,8.7000    ,1.2345    ,0\n"
END = "20240131 235200000,0.1       ,9.3456    ,0\n"
TEXT = FIRST * 2 + BAD * 2 + END + LAST * 2
LEFT = at("2024-01-31 23:50:00")
START = at("2024-01-31 23:51:00")
STOP = at("2024-01-31 23:53:00")
RIGHT = at("2024-01-31 23:55:00")


def review(item):
    return dict(
        pair=PLAN.instrument,
        source_sha256=item.sha256,
        source_rows=7,
        first_row=3,
        last_row=5,
        first_stamp="20240131 235100000",
        last_stamp="20240131 235200000",
        reason="minute-precision-mixed-order",
        status="approved",
        evidence_sha256="d" * 64,
        approval_ref="synthetic-private-owner",
    )


def write(directory, *records):
    with (directory / "range-exclusions.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def decode(item, directory, clock=CLOCK):
    return read_month(
        item.path,
        CALENDAR,
        clock=clock,
        ledger=load_ledger(directory),
        sides=load_sides(directory),
        ranges=load_ranges(directory),
    )


def test_counts_positions_precision_and_price_free_cli(tmp_path, capsys):
    item = fixture(tmp_path, TEXT)
    write_review(tmp_path)
    write(tmp_path, review(item))
    month = decode(item, tmp_path)
    assert isinstance(month, Month)
    q = month.quality
    assert q.rows == 4 and q.source_rows == 7 and q.exclusion.count == 3
    assert (q.exclusion.start_us, q.exclusion.end_us) == (START, STOP)
    assert q.fractional_digits == 0 and q.coverage.identical_duplicates == 2
    assert q.coverage.repeated_timestamps == 2 and q.coverage.tied_groups == 2
    kept = list(month.rows(100))
    assert [t.row_number for t in kept] == [1, 2, 6, 7]
    assert [t.position.sequence for t in kept] == [100, 101, 105, 106]
    assert [t.exact_duplicate for t in kept] == [False, True, False, True]
    expected = "".join(f"{n},{line}" for n, line in [(1, FIRST), (2, FIRST), (6, LAST), (7, LAST)])
    assert q.decoded_sha256 == hashlib.sha256((expected + "ask-first").encode()).hexdigest()
    with pytest.raises(ValueError):
        list(month.rows(2**64 - 6))
    with pytest.raises(ValueError):
        replace(month, quality=replace(q, exclusion=None)).verify_snapshot()
    args = [
        str(item.path),
        "--patch-dir",
        str(tmp_path),
        "--development-us",
        str(PLAN.periods[0].start_us),
        str(PLAN.periods[0].end_us),
    ]
    assert inspect_month.main(args) == 0
    report = capsys.readouterr()
    assert not report.err and json.loads(report.out)["exclusion"] == asdict(q.exclusion)
    assert all(s not in report.out for s in ("synthetic-private-owner", "9.3456", str(tmp_path)))


def test_serial_parallel_counts_bars_and_scoped_inspection(tmp_path):
    folder = tmp_path / "histdata" / "EURUSD"
    folder.mkdir(parents=True)
    patch = folder.parent / "patch"
    write_review(patch)
    _, b = inventory(folder, sources(folder))
    item = fixture(folder, TEXT)
    write(patch, review(item))
    out = tmp_path / "serial"
    raw = publish(out, [item, b], None)
    assert raw == publish(tmp_path / "parallel", [item, b], patch, 2)
    meta = json.loads(raw)
    assert meta["rows"] == 4 + b.rows and meta["months"][1]["first_sequence"] == 7
    assert b"synthetic-private-owner" not in raw and b"9.3456" not in raw
    ticks = rows(out, meta, "development", "ticks")
    assert [t["source_sequence"] for t in ticks[:5]] == [0, 1, 5, 6, 7]
    assert [t["source_row"] for t in ticks[:5]] == [1, 2, 6, 7, 1]
    (bar,) = [
        v
        for v in rows(out, meta, "development", "bars")
        if v["timeframe"] == "5m" and v["start_us"] == LEFT
    ]
    assert bar["quote_count"] == 4 and bar["coverage"] == "partial"
    assert (bar["ask_high"], bar["bid_low"], bar["spread_high"]) == (13003, 12000, 4)
    assert tuple(_slices(meta, Period(LEFT, RIGHT))) == (
        MonthSlice(Period(LEFT, START), "imported"),
        MonthSlice(Period(START, STOP), "approved-exclusion"),
        MonthSlice(Period(STOP, RIGHT), "imported"),
    )
    assert tuple(_slices(meta, Period(START + 1, STOP - 1))) == (
        MonthSlice(Period(START + 1, STOP - 1), "approved-exclusion"),
    )
    write(patch, review(item) | dict(approval_ref="different"))
    changed = json.loads(publish(tmp_path / "different", [item, b], patch))
    assert changed != meta and changed["files"] == meta["files"]
    write_review(patch, approval(item, 6))
    corrected = json.loads(publish(tmp_path / "corrected", [item, b], patch))
    tick = rows(tmp_path / "corrected", corrected, "development", "ticks")[2]
    assert tick["bid"] == 19234 and tick["source_row"] == 6
    assert hashlib.sha256(item.path.read_bytes()).hexdigest() == item.sha256


@pytest.mark.parametrize("status", ["rejected", "provisional", "unresolved"])
def test_no_approval_preserves_quarantine_and_legacy_versions(tmp_path, status):
    items = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path)
    raw = publish(tmp_path / "plain", items, tmp_path)
    write(tmp_path, review(items[0]) | dict(status=status))
    assert load_ranges(tmp_path) == ()
    assert publish(tmp_path / "unchanged", items, tmp_path) == raw
    assert b'"exclusion"' not in raw
    item = fixture(tmp_path, TEXT)
    write(tmp_path, review(item) | dict(status=status))
    result = decode(item, tmp_path)
    assert isinstance(result, Quarantine) and result.reason == "mixed-order"


@pytest.mark.parametrize(
    "change",
    [
        dict(first_row=1),
        dict(first_row="03"),
        dict(first_row=5),
        dict(last_row=7),
        dict(last_row=8),
        dict(first_stamp="20240201 000000"),
        dict(last_stamp="20240131 235201"),
        dict(approval_ref=" "),
        dict(status="Approved"),
        dict(evidence_sha256=""),
        dict(reason="other"),
        dict(source_sha256="not-a-digest"),
    ],
)
def test_malformed_decisions_block(tmp_path, change):
    write(tmp_path, review(fixture(tmp_path, TEXT)) | change)
    with pytest.raises(InvalidReview):
        load_ranges(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        dict(pair="USDJPY"),
        dict(source_sha256="0" * 64),
        dict(source_rows=8),
        dict(first_row=4),
        dict(last_row=4),
        dict(first_stamp="20240131 235100"),
        dict(last_stamp="20240131 235300000"),
    ],
)
def test_must_match_the_whole_source(tmp_path, change):
    item = fixture(tmp_path, TEXT)
    write_review(tmp_path)
    write(tmp_path, review(item) | change)
    result = decode(item, tmp_path)
    assert isinstance(result, Quarantine) and result.finding == Finding.IMPORTER_DEFECT


@pytest.mark.parametrize(
    "text",
    [
        TEXT.replace("0.1       ", "9.9       "),
        TEXT.replace(BAD * 2, BAD + BAD.replace("235100", "235101")),
        TEXT.replace(BAD * 2, BAD + BAD.replace("235100", "235000")),
        TEXT.replace("235310", "235259"),
        TEXT.replace("235051", "235100"),
        TEXT.replace(BAD * 2, BAD + BAD.replace("1.2345", "0")),
    ],
)
def test_no_unverified_defect_or_retained_time_overlap(tmp_path, text):
    item = fixture(tmp_path, text)
    write_review(tmp_path)
    write(tmp_path, review(item))
    assert isinstance(decode(item, tmp_path), Quarantine)


def test_split_and_conflicting_review_guards(tmp_path):
    item = fixture(tmp_path, TEXT)
    entry = review(item)
    write_review(tmp_path)
    write(tmp_path, entry, entry)
    with pytest.raises(InvalidReview):
        load_ranges(tmp_path)
    write(tmp_path, entry)
    (original,) = load_ranges(tmp_path)
    result = read_month(item.path, CALENDAR, clock=CLOCK, ranges=(replace(original, first=4),))
    assert isinstance(result, Quarantine)
    for scope in (None, Period(START + 1, RIGHT), Period(LEFT, STOP - 1), PLAN.periods[1]):
        assert isinstance(decode(item, tmp_path, replace(CLOCK, development=scope)), Quarantine)
    for change in (
        approval(item, 4),
        approval(item, 7) | dict(verified_stamp_utc="2024-02-01T04:51:30Z"),
    ):
        write_review(tmp_path, change)
        assert isinstance(decode(item, tmp_path), Quarantine)
    write_review(tmp_path)
    write_sides(tmp_path, decision(item))
    assert isinstance(decode(item, tmp_path), Quarantine)


def test_conflicting_inventory_and_revoked_decision(tmp_path, monkeypatch):
    _, b = inventory(tmp_path, sources(tmp_path))
    item = fixture(tmp_path, TEXT)
    write_review(tmp_path)
    write(tmp_path, review(item))
    defect = read_month(item.path, CALENDAR).confirm_vendor_defect(item.sha256)
    excluded = Absence(item.month, defect, "test", "d" * 64)
    for i, source in enumerate(
        (Absence(item.month), replace(item, exclusion=excluded), replace(item, rows=8))
    ):
        with pytest.raises(InvalidReview):
            publish(tmp_path / str(i), [source, b], tmp_path)
    original = market_archive._build

    def revoke(*args, **kwargs):
        raw = original(*args, **kwargs)
        (tmp_path / "range-exclusions.csv").unlink()
        return raw

    monkeypatch.setattr(market_archive, "_build", revoke)
    with pytest.raises(InvalidReview):
        publish(tmp_path / "revoked", [item, b], tmp_path)


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
def test_partial_month_quality_and_replay_on_host(tmp_path, media):
    home = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        runtime.write(
            "settings.json",
            cfg | {"market_policy": asdict(ReadPolicy(PLAN.revision, *PLAN.periods))},
        )
        item = fixture(tmp_path, TEXT)
        patch = tmp_path / "patch"
        write_review(patch)
        write(patch, review(item))
        version = market_archive.publish_archive(PLAN, [item], workers=2, patch_dir=patch)
        assert version == market_archive.publish_archive(PLAN, [item], patch_dir=patch)
        status = cli("start")
        with channel(cfg["port"]) as conn:
            headers = metadata() + (("x-pythia-launch", status["launch"]),)
            reader = api.MarketDataStub(conn)
            req = bars(version, "range")
            req.page.limit = 32
            q = req.query
            q.range.start_utc_us = LEFT
            q.range.end_utc_us = RIGHT
            report = reader.InspectQuality(
                pb.InspectQualityRequest(
                    page=pb.MarketPageRequest(request_id="inspect", limit=8),
                    key=q.key,
                    policy_revision=PLAN.revision,
                    range=q.range,
                ),
                metadata=headers,
                timeout=5,
            )
            assert [m.rows for m in report.months] == [2, 0, 2]
            assert report.months[1].disposition == pb.MonthlyQuality.APPROVED_EXCLUSION
            for cursor in (START, START + 1, RIGHT):
                q.cursor.available_utc_us = cursor
                req.page.request_id = f"range-{cursor}"
                result = reader.ReadBars(req, metadata=headers, timeout=5)
                assert len(result.series) == 6
                for series in result.series:
                    if cursor == START:
                        assert not series.gaps
                    else:
                        (gap,) = series.gaps
                        assert gap.reason == pb.MarketGap.APPROVED_EXCLUSION
                        assert (gap.range.start_utc_us, gap.range.end_utc_us) == (
                            START,
                            min(STOP, cursor),
                        )
                    assert sum(b.quote_count for b in series.bars) == (4 if cursor == RIGHT else 2)
    finally:
        cleanup(home, DB)
