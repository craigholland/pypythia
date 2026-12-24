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
from backend.domain.errors import InvalidReview, ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Finding, Quarantine
from backend.domain.market_replay import MonthSlice
from backend.domain.market_time import micros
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
SECOND = 1_000_000
NEGATIVE = "20240131 235138000,-.0030,-.0040,0\n"
ZERO = "20240131 235207000,0,0,0\n"
SECONDS = FIRST * 2 + NEGATIVE * 2 + ZERO + LAST * 2
LABEL_A = at("2024-01-31 23:51:38")
LABEL_B = at("2024-01-31 23:52:07")
SPLIT = ((LABEL_A, LABEL_A + SECOND), (LABEL_B, LABEL_B + SECOND))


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


def seconds_review(item):
    return review(item) | dict(
        reason="nonpositive-second-labels",
        first_stamp="20240131 235138000",
        last_stamp="20240131 235207000",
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


@pytest.mark.parametrize(
    ("before", "after", "left", "right"),
    [
        ("232600", "234100", False, False),
        ("232600", "234600", False, False),
        ("232559", "234100", True, False),
        ("233059", "234601", False, True),
        ("232000", "235000", True, True),
    ],
)
def test_approved_minutes_never_inflate_unexplained_gaps(
    tmp_path, capsys, before, after, left, right
):
    text = TEXT.replace("235051", before).replace("235310", after)
    item = fixture(
        tmp_path, text.replace("235100000", "233100000").replace("235200000", "234000000")
    )
    write_review(tmp_path)
    write(
        tmp_path,
        review(item) | dict(first_stamp="20240131 233100000", last_stamp="20240131 234000000"),
    )
    q = decode(item, tmp_path).quality
    gap = q.exclusion
    expected = []
    if left:
        expected.append((micros(q.coverage.first_utc), gap.start_us))
    if right:
        expected.append((gap.end_us, micros(q.coverage.last_utc)))
    assert [(micros(g.before), micros(g.after)) for g in q.coverage.gaps] == expected
    bounds = PLAN.periods[0]
    assert (
        inspect_month.main(
            [
                str(item.path),
                "--patch-dir",
                str(tmp_path),
                "--development-us",
                str(bounds.start_us),
                str(bounds.end_us),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["exclusion"] == asdict(gap)
    assert [g["unexplained"] for g in report["coverage"]["gaps"]] == [True] * len(expected)


def test_coverage_after_an_exclusion_still_subtracts_weekends(tmp_path):
    text = TEXT.replace("31 235051", "26 164959").replace("31 235310", "28 170200")
    item = fixture(
        tmp_path, text.replace("31 235100", "26 165000").replace("31 235200", "26 165900")
    )
    write_review(tmp_path)
    write(
        tmp_path,
        review(item) | dict(first_stamp="20240126 165000000", last_stamp="20240126 165900000"),
    )
    q = decode(item, tmp_path).quality
    (weekend,) = q.coverage.gaps
    assert micros(weekend.before) == q.exclusion.end_us
    assert weekend.closed.total_seconds() == 48 * 3600
    assert weekend.open_elapsed.total_seconds() == 120
    assert not weekend.unexplained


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
    meta["months"][0]["quality"] = None
    with pytest.raises(ReadDenied):
        tuple(_slices(meta, Period(LEFT, RIGHT)))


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


def test_isolated_seconds_preserve_positions_gaps_and_retry_identity(tmp_path):
    _, following = inventory(tmp_path, sources(tmp_path))
    item = fixture(tmp_path, SECONDS)
    write_review(tmp_path)
    assert decode(item, tmp_path).reason == "invalid-value"
    write(tmp_path, seconds_review(item))
    month = decode(item, tmp_path)
    q = month.quality
    assert q.exclusion.intervals == SPLIT and q.exclusion.count == 3
    assert q.rows == 4 and q.source_rows == 7 and q.coverage.identical_duplicates == 2
    assert not q.coverage.gaps
    assert [tick.row_number for tick in month.rows(1)] == [1, 2, 6, 7]
    out = tmp_path / "one"
    raw = publish(out, [item, following], tmp_path)
    assert raw == publish(tmp_path / "two", [item, following], tmp_path, 2)
    meta = json.loads(raw)
    block = meta["months"][0]["quality"]["exclusion"]
    assert "start_us" not in block and "end_us" not in block
    assert b"-.0030" not in raw and b"synthetic-private-owner" not in raw
    assert meta["rows"] == 4 + following.rows and meta["months"][1]["first_sequence"] == 7
    ticks = rows(out, meta, "development", "ticks")
    assert [t["source_sequence"] for t in ticks[:5]] == [0, 1, 5, 6, 7]
    (bar,) = [
        b
        for b in rows(out, meta, "development", "bars")
        if b["timeframe"] == "5m" and b["start_us"] == LEFT
    ]
    assert bar["coverage"] == "partial" and bar["quote_count"] == 4
    assert tuple(_slices(meta, Period(LABEL_A + 1, LABEL_B + 1))) == (
        MonthSlice(Period(LABEL_A + 1, LABEL_A + SECOND), "approved-exclusion"),
        MonthSlice(Period(LABEL_A + SECOND, LABEL_B), "imported"),
        MonthSlice(Period(LABEL_B, LABEL_B + 1), "approved-exclusion"),
    )
    for invalid in (
        None,
        [],
        [SPLIT[0]],
        [*SPLIT, SPLIT[0]],
        [SPLIT[1], SPLIT[0]],
        [SPLIT[0], SPLIT[0]],
        [SPLIT[0], [LABEL_B, RIGHT]],
        [[LABEL_A + 1, LABEL_A + SECOND + 1], SPLIT[1]],
    ):
        block["intervals"] = invalid
        with pytest.raises(ReadDenied):
            tuple(_slices(meta, Period(LEFT, RIGHT)))


def test_separate_seconds_do_not_absorb_long_unobserved_time(tmp_path):
    text = SECONDS.replace("235051", "230101").replace("235138", "231100")
    write_review(tmp_path)
    item = fixture(tmp_path, text)
    write(tmp_path, seconds_review(item) | dict(first_stamp="20240131 231100000"))
    q = decode(item, tmp_path).quality
    first = at("2024-01-31 23:11:00")
    assert [(micros(g.before), micros(g.after)) for g in q.coverage.gaps] == [
        (micros(q.coverage.first_utc), first),
        (first + SECOND, LABEL_B),
    ]


@pytest.mark.parametrize(
    "text",
    [
        SECONDS.replace("-.0030", "1.3000"),
        SECONDS.replace("-.0040", "1.4000"),
        SECONDS.replace(NEGATIVE * 2, NEGATIVE + NEGATIVE.replace("235138000", "235139000")),
        SECONDS.replace(NEGATIVE * 2, NEGATIVE + NEGATIVE.replace("235138000", "235138001")),
        SECONDS.replace("235051", "235138"),
        SECONDS.replace("235310", "235207"),
        SECONDS.replace("-.0040,0", "-.0040,-1"),
        SECONDS.replace("235207", "235208"),
        TEXT,
    ],
)
def test_reject_unverified_seconds_and_overreach(tmp_path, text):
    write_review(tmp_path)
    item = fixture(tmp_path, text)
    write(tmp_path, seconds_review(item))
    assert isinstance(decode(item, tmp_path), Quarantine)


def test_seconds_need_active_nonconflicting_approval(tmp_path):
    item = fixture(tmp_path, SECONDS)
    record = seconds_review(item)
    write_review(tmp_path)
    for change in (dict(first_stamp="20240131 235138001"), dict(last_stamp=record["first_stamp"])):
        write(tmp_path, record | change)
        with pytest.raises(InvalidReview):
            load_ranges(tmp_path)
    for change in (
        dict(first_row=2),
        dict(last_row=6),
        dict(source_rows=8),
        dict(source_sha256="2" * 64),
        dict(status="rejected"),
        dict(status="provisional"),
        dict(status="unresolved"),
    ):
        write(tmp_path, record | change)
        assert isinstance(decode(item, tmp_path), Quarantine)
    write(tmp_path, record)
    for scope in (None, Period(LABEL_A + 1, RIGHT), Period(LEFT, LABEL_B + SECOND - 1)):
        assert isinstance(decode(item, tmp_path, replace(CLOCK, development=scope)), Quarantine)
    write_review(tmp_path, approval(item, 4))
    assert isinstance(decode(item, tmp_path), Quarantine)
    write_review(tmp_path)
    write_sides(tmp_path, decision(item))
    assert isinstance(decode(item, tmp_path), Quarantine)


@pytest.mark.parametrize(
    ("text", "decision_for", "intervals"),
    [(TEXT, review, ((START, STOP),)), (SECONDS, seconds_review, SPLIT)],
)
@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
def test_partial_month_quality_and_replay_on_host(tmp_path, media, text, decision_for, intervals):
    home = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        runtime.write(
            "settings.json",
            cfg | {"market_policy": asdict(ReadPolicy(PLAN.revision, *PLAN.periods))},
        )
        item = fixture(tmp_path, text)
        patch = tmp_path / "patch"
        write_review(patch)
        write(patch, decision_for(item))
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
            assert [m.rows for m in report.months] == [2] + [0] * (2 * len(intervals) - 1) + [2]
            assert [
                i
                for i, m in enumerate(report.months)
                if m.disposition == pb.MonthlyQuality.APPROVED_EXCLUSION
            ] == list(range(1, 2 * len(intervals), 2))
            cursors = {v for a, b in intervals for v in (a, a + 1, b)}
            for cursor in sorted(cursors | {RIGHT}):
                q.cursor.available_utc_us = cursor
                req.page.request_id = f"range-{cursor}"
                result = reader.ReadBars(req, metadata=headers, timeout=5)
                assert len(result.series) == 6
                for series in result.series:
                    assert all(g.reason == pb.MarketGap.APPROVED_EXCLUSION for g in series.gaps)
                    assert [(g.range.start_utc_us, g.range.end_utc_us) for g in series.gaps] == [
                        (a, min(b, cursor)) for a, b in intervals if a < cursor
                    ]
                    assert sum(b.quote_count for b in series.bars) == (4 if cursor == RIGHT else 2)
    finally:
        cleanup(home, DB)
