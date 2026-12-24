"""Exercise approved column layouts on generated archives and private synthetic ledgers."""

import csv
import hashlib
import json
import os
from dataclasses import asdict, replace
from zipfile import ZipFile

import pytest
from test_corrections import approval, publish, write_review
from test_live import cleanup, cli
from test_live_backup import media as media
from test_live_market_reader import bars
from test_live_storage import DB, manage
from test_market_archive import inventory
from test_market_publication import CALENDAR, PLAN, rows, sources

from backend import market_archive
from backend.adapters import runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.errors import InvalidReview
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Finding, Quarantine, SideSwitch
from backend.domain.market_time import SourceClock
from backend.exposure import maintain
from backend.market_archive import SurveyedMonth
from backend.market_data.corrections import load_ledger, load_sides
from backend.market_data.histdata import Month, read_month
from backend.market_publication import Absence
from pythia_api.v1 import market_pb2_grpc as api
from tools import inspect_month

CLOCK = SourceClock(CALENDAR.new_york, PLAN.periods[0])
FIRST = "20240131 235958,1.0007,1.0000,1.50\n"
ASK = "20240131 235959,1.2002,1.2000,0\n"
BID = "20240131 235959,1.2000,1.2002,0\n"
TEXT = FIRST + ASK + ASK + BID + BID


def fixture(folder, text=TEXT):
    path = folder / "HISTDATA_COM_ASCII_EURUSD_T_202401.zip"
    with ZipFile(path, "w") as bundle:
        bundle.writestr("EURUSD_202401.csv", text)
    return SurveyedMonth(
        "202401", path, hashlib.sha256(path.read_bytes()).hexdigest(), len(text.splitlines())
    )


def decision(item):
    return dict(
        pair="EURUSD",
        source_sha256=item.sha256,
        source_rows=item.rows,
        switch_row=4,
        previous_stamp="20240131 235959",
        switch_stamp="20240131 235959",
        before="ask-first",
        after="bid-first",
        status="approved",
        evidence_sha256="e" * 64,
        reviewer="fixture-owner",
    )


def write_sides(folder, *entries):
    with (folder / "side-order-review.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(entries[0]))
        writer.writeheader()
        writer.writerows(entries)


def test_boundary_inside_tie_keeps_raw_identity_and_canonical_coverage(tmp_path, capsys):
    item = fixture(tmp_path)
    entry = decision(item)
    write_review(tmp_path)
    write_sides(tmp_path, entry)
    sides = load_sides(tmp_path)
    month = read_month(item.path, CALENDAR, clock=CLOCK, sides=sides)
    assert isinstance(month, Month)
    q = month.quality
    assert isinstance(q.order, SideSwitch) and q.order.switch_row == 4
    assert q.coverage.identical_duplicates == 2 and q.coverage.differing_price_groups == 0
    assert q.coverage.repeated_timestamps == 3
    expected = "".join(f"{i},{line}\n" for i, line in enumerate(TEXT.splitlines(), 1))
    assert (
        q.decoded_sha256
        == hashlib.sha256((expected + "ask-first@1,bid-first@4").encode()).hexdigest()
    )
    quotes = list(month.rows(8))
    assert [v.position.sequence for v in quotes] == list(range(8, 13))
    assert [v.row_number for v in quotes if v.exact_duplicate] == [3, 5]
    assert [(str(t.bid), str(t.ask)) for t in quotes[1:]] == [("1.2000", "1.2002")] * 4
    assert str(quotes[0].source_volume) == "1.50"
    with pytest.raises(ValueError, match="Changed"):
        replace(month, quality=replace(q, order=replace(q.order, switch_row=2))).verify_snapshot()
    args = [str(item.path), "--patch-dir", str(tmp_path)]
    assert inspect_month.main(args) == 1
    assert json.loads(capsys.readouterr().out)["finding"] == Finding.IMPORTER_DEFECT
    assert (
        inspect_month.main(
            args + ["--development-us", str(PLAN.periods[0].start_us), str(PLAN.periods[0].end_us)]
        )
        == 0
    )
    report = capsys.readouterr()
    assert not report.err and json.loads(report.out)["order"] == asdict(q.order)
    assert "fixture-owner" not in report.out and "1.2002" not in report.out


def test_reverse_layout_and_equal_quotes_off_the_boundary(tmp_path):
    equal = "20240131 235959,1.2000,1.2000,0\n"
    item = fixture(tmp_path, equal + BID + BID + ASK + equal)
    write_sides(tmp_path, decision(item) | dict(before="bid-first", after="ask-first"))
    month = read_month(item.path, CALENDAR, clock=CLOCK, sides=load_sides(tmp_path))
    assert isinstance(month, Month)
    assert month.quality.coverage.differing_price_groups == 1
    assert month.quality.coverage.identical_duplicates == 2
    ticks = list(month.rows(0))
    assert all(t.bid <= t.ask for t in ticks)
    assert ticks[0].bid == ticks[0].ask == ticks[-1].ask
    assert ticks[2].bid == ticks[3].bid and ticks[2].ask == ticks[3].ask


def test_serial_parallel_bars_and_review_identity(tmp_path):
    root = tmp_path / "histdata"
    folder = root / "EURUSD"
    folder.mkdir(parents=True)
    _, second = inventory(folder, sources(folder))
    item = fixture(folder)
    patch = root / "patch"
    write_review(patch)
    entry = decision(item)
    write_sides(patch, entry)
    out = tmp_path / "serial"
    raw = publish(out, [item, second], None)
    assert raw == publish(tmp_path / "parallel", [item, second], patch, 2)
    meta = json.loads(raw)
    quality = meta["months"][0]["quality"]
    assert quality["order"]["review_sha256"] == load_sides(patch)[0].order.review_sha256
    assert quality["order"]["evidence_sha256"] == entry["evidence_sha256"]
    assert b"fixture-owner" not in raw
    ticks = rows(out, meta, "development", "ticks")
    assert [(t["bid"], t["ask"]) for t in ticks[:5]] == [(10000, 10007)] + [(12000, 12002)] * 4
    assert ticks[5]["source_sequence"] == 5 and ticks[5]["source_row"] == 1
    (bar,) = [
        b
        for b in rows(out, meta, "development", "bars")
        if b["timeframe"] == "5m" and b["quote_count"] == 5
    ]
    assert (bar["bid_open"], bar["ask_close"], bar["spread_low"], bar["spread_high"]) == (
        10000,
        12002,
        2,
        7,
    )
    assert hashlib.sha256(item.path.read_bytes()).hexdigest() == item.sha256
    write_sides(patch, entry | dict(reviewer="another"))
    changed = json.loads(publish(tmp_path / "another", [item, second], patch))
    assert changed != meta and changed["files"] == meta["files"]
    write_review(patch, approval(item, 2))
    corrected = publish(tmp_path / "corrected", [item, second], patch)
    q = json.loads(corrected)["months"][0]["quality"]
    assert q["coverage"]["differing_price_groups"] == 1 and q["corrections"][0]["row"] == 2
    tick = rows(tmp_path / "corrected", json.loads(corrected), "development", "ticks")[1]
    assert (tick["bid"], tick["ask"]) == (19234, 19238)


@pytest.mark.parametrize("status", ["unresolved", "provisional", "rejected"])
def test_inactive_decisions_never_infer_a_switch_or_change_a_version(tmp_path, status):
    a, b = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path)
    before = publish(tmp_path / "before", [a, b], tmp_path)
    write_sides(tmp_path, decision(a) | dict(status=status, switch_row=2))
    assert load_sides(tmp_path) == ()
    assert before == publish(tmp_path / "after", [a, b], tmp_path)
    item = fixture(tmp_path)
    write_sides(tmp_path, decision(item) | dict(status=status))
    q = read_month(item.path, CALENDAR, clock=CLOCK, sides=load_sides(tmp_path))
    assert isinstance(q, Quarantine) and q.reason == "mixed-order"


@pytest.mark.parametrize(
    "change",
    [
        dict(switch_row="01"),
        dict(switch_row=1),
        dict(switch_row=6),
        dict(source_rows=0),
        dict(status="APPROVED"),
        dict(reviewer=" "),
        dict(evidence_sha256="invalid"),
        dict(previous_stamp="20240132 235959"),
        dict(switch_stamp="20240201 000000"),
        dict(after="ask-first"),
        dict(before="unknown"),
        dict(pair="eurusd"),
    ],
)
def test_invalid_approvals_fail_closed(tmp_path, change):
    write_sides(tmp_path, decision(fixture(tmp_path)) | change)
    with pytest.raises(InvalidReview):
        load_sides(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        dict(pair="EURGBP"),
        dict(source_sha256="f" * 64),
        dict(source_rows=6),
        dict(previous_stamp="20240131 235958"),
        dict(switch_stamp="20240131 235958"),
        dict(switch_row=3),
        dict(switch_row=5),
        dict(before="bid-first", after="ask-first"),
    ],
)
def test_review_must_match_the_actual_file_and_every_observation(tmp_path, change):
    item = fixture(tmp_path)
    write_sides(tmp_path, decision(item) | change)
    q = read_month(item.path, CALENDAR, clock=CLOCK, sides=load_sides(tmp_path))
    assert isinstance(q, Quarantine) and q.finding == Finding.IMPORTER_DEFECT


def test_source_signs_scope_and_reconstruction(tmp_path):
    for text in (
        FIRST + ASK + BID + BID + BID,
        FIRST + ASK + ASK + BID + ASK,
        FIRST + ASK + ASK + BID.replace("1.2002", "1.2000") + BID,
    ):
        item = fixture(tmp_path, text)
        write_review(tmp_path, approval(item, 5))
        write_sides(tmp_path, decision(item))
        result = read_month(
            item.path,
            CALENDAR,
            clock=CLOCK,
            sides=load_sides(tmp_path),
            ledger=load_ledger(tmp_path),
        )
        assert isinstance(result, Quarantine) and result.finding == Finding.IMPORTER_DEFECT
    item = fixture(tmp_path)
    entry = decision(item)
    write_sides(tmp_path, entry, entry)
    with pytest.raises(InvalidReview):
        load_sides(tmp_path)
    write_sides(tmp_path, entry)
    (review,) = load_sides(tmp_path)
    late = SourceClock(CALENDAR.new_york, PLAN.periods[1])
    for clock, sides in (
        (late, (review,)),
        (CLOCK, (replace(review, rows=9),)),
        (CLOCK, (review, review)),
    ):
        assert isinstance(read_month(item.path, CALENDAR, clock=clock, sides=sides), Quarantine)


def test_missing_excluded_and_revoked_review(tmp_path, monkeypatch):
    _, b = inventory(tmp_path, sources(tmp_path))
    item = fixture(tmp_path)
    entry = decision(item)
    write_review(tmp_path)
    write_sides(tmp_path, entry)
    fault = read_month(item.path, CALENDAR)
    excluded = Absence(item.month, fault.confirm_vendor_defect(item.sha256), "fixture", "f" * 64)
    for i, bad in enumerate(
        [Absence(item.month), replace(item, exclusion=excluded), replace(item, rows=6)]
    ):
        with pytest.raises(InvalidReview):
            publish(tmp_path / str(i), [bad, b], tmp_path)
    original = market_archive._build

    def revoke(*args, **kwargs):
        result = original(*args, **kwargs)
        (tmp_path / "side-order-review.csv").unlink()
        return result

    monkeypatch.setattr(market_archive, "_build", revoke)
    with pytest.raises(InvalidReview):
        publish(tmp_path / "revoked", [item, b], tmp_path)


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
def test_reviewed_switch_registration_and_authenticated_replay(tmp_path, media):
    home = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        runtime.write(
            "settings.json",
            cfg | {"market_policy": asdict(ReadPolicy(PLAN.revision, *PLAN.periods))},
        )
        _, second = inventory(tmp_path, sources(tmp_path))
        item = fixture(tmp_path)
        patch = tmp_path / "patch"
        write_review(patch)
        write_sides(patch, decision(item))
        items = [item, second]
        version = market_archive.publish_archive(PLAN, items, workers=2, patch_dir=patch)
        assert version == market_archive.publish_archive(PLAN, items, patch_dir=patch)
        status = cli("start")
        with channel(cfg["port"]) as conn:
            headers = metadata() + (("x-pythia-launch", status["launch"]),)
            data = api.MarketDataStub(conn).ReadBars(
                bars(version, "sides", 6), metadata=headers, timeout=5
            )
            bar = data.series[0].bars[0]
            assert bar.quote_count == 7 and bar.bid.low == 10000 and bar.ask.high == 13005
    finally:
        cleanup(home, DB)
