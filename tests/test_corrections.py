"""Test private approvals on generated archives. Keep all comparisons offline."""

import csv
import hashlib
import json
import os
from dataclasses import asdict, replace
from decimal import Decimal
from zipfile import ZipFile

import pytest
from test_live import cleanup, cli
from test_live_backup import media as media
from test_live_market_reader import bars
from test_live_storage import DB, manage
from test_market_archive import inventory
from test_market_publication import CALENDAR, PLAN, at, rows, sources

from backend import market_archive
from backend.adapters import market_catalog, runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.errors import InvalidReview
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Finding, Quarantine
from backend.exposure import maintain
from backend.market_archive import SurveyedMonth, _archive
from backend.market_data.corrections import load_ledger
from backend.market_data.histdata import Month, read_month
from backend.market_publication import Absence
from pythia_api.v1 import market_pb2_grpc as api
from tools import inspect_month

FIELDS = (
    "pair source_sha256 csv_row raw_stamp raw_first raw_second reason "
    "context_file context_locator forexite_low_at_plus5 forexite_high_at_plus5 "
    "status verified_bid verified_ask verified_stamp_utc evidence_url evidence_locator reviewer"
).split()


def write_review(directory, *entries):
    directory.mkdir(exist_ok=True)
    with (directory / "price-review.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(entries)


def approval(item, row=1):
    with ZipFile(item.path) as z:
        stamp, a, b, _ = z.read(z.namelist()[0]).decode().splitlines()[row - 1].split(",")
    return dict(
        pair="EURUSD",
        source_sha256=item.sha256,
        csv_row=row,
        raw_stamp=stamp,
        raw_first=a.strip(),
        raw_second=b.strip(),
        reason="synthetic",
        status="approved",
        verified_bid="1.9234",
        verified_ask="1.9238",
        evidence_url="https://evidence.invalid/synthetic",
        evidence_locator="entry, A",
        reviewer="private-reviewer",
    )


def publish(folder, items, directory, workers=1):
    folder.mkdir()
    raw = _archive(folder, PLAN, items, workers, directory)
    (folder / "manifest.json").write_bytes(raw)
    market_catalog._verify(folder, raw)
    return raw


def test_conventional_inventory_loads_only_its_sibling_review(tmp_path):
    root = tmp_path / "histdata"
    folder = root / "EURUSD"
    folder.mkdir(parents=True)
    items = inventory(folder, sources(folder))
    original = publish(tmp_path / "before", items, None)
    directory = root / "patch"
    write_review(directory, approval(items[0]))
    changed = publish(tmp_path / "implicit", items, None)
    assert changed != original and changed == publish(tmp_path / "explicit", items, directory)
    (directory / "price-review.csv").unlink()
    with pytest.raises(InvalidReview):
        publish(tmp_path / "missing", items, None)


def test_unapproved_material_is_inert_and_byte_identical(tmp_path):
    items = inventory(tmp_path, sources(tmp_path))
    directory = tmp_path / "patch"
    write_review(
        directory,
        *(
            approval(items[0], n) | {"status": s}
            for n, s in enumerate(("unresolved", "provisional", "rejected"), 1)
        ),
    )
    (directory / "no-match.csv").write_text("untrusted")
    (directory / "candidates.parquet").write_bytes(b"not a data file")
    assert load_ledger(directory) == ()
    assert publish(tmp_path / "clean", items, None) == publish(
        tmp_path / "review", items, directory, 2
    )


def test_approved_rows_rebuild_ticks_bars_evidence_and_parallel_identity(tmp_path, capsys):
    items = inventory(tmp_path, sources(tmp_path))
    a, b = items
    directory = tmp_path / "patch"
    price = approval(b)
    clock = approval(a, 2) | dict(
        verified_bid="", verified_ask="", verified_stamp_utc="2024-02-01T04:59:57Z"
    )
    write_review(directory, price, clock)
    ledger = load_ledger(directory)
    result = read_month(a.path, CALENDAR, ledger=ledger)
    assert isinstance(result, Month)
    tick = list(result.rows(0))[1]
    assert tick.exact_duplicate and tick.raw_timestamp == "20240131 235959"
    assert tick.position.available_at.isoformat() == "2024-02-01T04:59:57+00:00"
    assert result.quality.coverage.tied_groups == 0
    assert result.quality.coverage.first_utc == tick.position.available_at
    assert inspect_month.main([str(b.path), "--patch-dir", str(directory)]) == 0
    report = capsys.readouterr()
    assert not report.err and json.loads(report.out)["corrections"][0]["row"] == 1
    out = tmp_path / "serial"
    raw = publish(out, items, directory)
    write_review(directory, clock, price)
    assert raw == publish(tmp_path / "parallel", items, directory, 2)
    assert raw != publish(tmp_path / "plain", items, None)
    meta = json.loads(raw)
    for item, record in zip(items, meta["months"], strict=True):
        assert hashlib.sha256(item.path.read_bytes()).hexdigest() == item.sha256
        quality = record["quality"]
        assert quality["source_sha256"] == item.sha256 and len(quality["corrections"]) == 1
        assert quality["csv_sha256"] == read_month(item.path, CALENDAR).quality.csv_sha256
    ticks = rows(out, meta, "development", "ticks")
    assert ticks[1]["available_us"] == at("2024-01-31 23:59:57") and ticks[1]["exact_duplicate"]
    assert (ticks[3]["bid"], ticks[3]["ask"], ticks[3]["source_row"]) == (19234, 19238, 1)
    assert any(bar["bid_high"] == 19234 for bar in rows(out, meta, "development", "bars"))
    for secret in ("private-reviewer", "evidence.invalid", "1.9234", str(directory)):
        assert secret not in repr(ledger) + report.out + raw.decode()
    write_review(directory, clock, price | {"reviewer": "other"})
    assert raw != publish(tmp_path / "other", items, directory)
    assert list(result.rows(0))[1].position == tick.position


def test_exact_duplicate_prices_ties_and_snapshot_drift(tmp_path):
    a, _ = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path, approval(a, 2))
    m = read_month(a.path, CALENDAR, ledger=load_ledger(tmp_path))
    assert isinstance(m, Month)
    first, second, _ = m.rows(0)
    assert second.exact_duplicate and first.bid != second.bid == Decimal("1.9234")
    assert m.quality.coverage.differing_price_groups == 1
    with pytest.raises(ValueError, match="Changed"):
        replace(m, _changes=()).verify_snapshot()


def test_caller_cannot_replace_a_price_or_duplicate_a_decision(tmp_path):
    a, _ = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path, approval(a))
    (entry,) = load_ledger(tmp_path)
    altered = replace(entry, prices=(Decimal("1.2222"), Decimal("1.3333")))
    write_review(tmp_path, approval(a) | {"verified_bid": "1.9100"})
    alternate = load_ledger(tmp_path)
    for forged in (
        (entry,) + alternate,
        (entry, altered),
        (entry, entry),
        (altered,),
        (replace(entry, digest="f" * 64),),
    ):
        q = read_month(a.path, CALENDAR, ledger=forged)
        assert isinstance(q, Quarantine) and q.finding == Finding.IMPORTER_DEFECT


def test_negative_price_requires_individual_approval_and_original_order(tmp_path):
    path = tmp_path / "HISTDATA_COM_ASCII_EURUSD_T_202401.zip"
    with ZipFile(path, "w") as bundle:
        bundle.writestr(
            "EURUSD_202401.csv", "20240101 030000,2,1,0\n" + "20240101 030001, -.5 , -1 ,0\n" * 2
        )
    item = SurveyedMonth("202401", path, hashlib.sha256(path.read_bytes()).hexdigest(), 3)
    assert isinstance(read_month(path, CALENDAR), Quarantine)
    write_review(tmp_path, approval(item, 2))
    q = read_month(path, CALENDAR, ledger=load_ledger(tmp_path))
    assert isinstance(q, Quarantine) and q.row_number == 3
    write_review(tmp_path, approval(item, 2), approval(item, 3))
    raw = publish(tmp_path / "fixed", [item], tmp_path)
    ticks = rows(tmp_path / "fixed", json.loads(raw), "development", "ticks")
    assert [t["bid"] for t in ticks] == [10000, 19234, 19234]
    assert ticks[-1]["exact_duplicate"] and ticks[-1]["source_sequence"] == 2


@pytest.mark.parametrize(
    "change",
    [
        {"status": "APPROVED"},
        {"verified_ask": ""},
        {"verified_bid": "-1"},
        {"verified_ask": "1"},
        {"verified_ask": "NaN"},
        {"verified_bid": "1e-3"},
        {"reviewer": " "},
        {"reviewer": "\x00"},
        {"evidence_locator": "x\x00"},
        {"evidence_url": "https://?example.com"},
        {"evidence_url": "https://:443/file"},
        {"evidence_url": "https://evidence.invalid:65536/file"},
        {"evidence_url": "https://../file"},
        {"evidence_locator": ""},
        {"evidence_url": ""},
        {"verified_stamp_utc": "2024-03-01T14:00:00Z"},
        {"verified_stamp_utc": "2024-01-01T12:34:56"},
        {"verified_stamp_utc": "2024-01-35T13:00:00Z"},
        {"csv_row": 0},
        {"csv_row": "01"},
        {"raw_stamp": "bad"},
        {"verified_bid": "", "verified_ask": ""},
    ],
)
def test_malformed_approval_blocks_without_leaking_input(tmp_path, change):
    a, _ = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path, approval(a) | change)
    with pytest.raises(InvalidReview, match="Invalid correction review"):
        load_ledger(tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        {"source_sha256": "1" * 64},
        {"pair": "USDCHF"},
        {"raw_stamp": "20240131 235958"},
        {"raw_first": "1.2"},
        {"raw_second": "1.3"},
        {"csv_row": 4},
        {"verified_stamp_utc": "2024-01-02T12:00:00.001Z"},
    ],
)
def test_wrong_original_or_precision_blocks_month(tmp_path, change):
    a, _ = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path, approval(a) | change)
    q = read_month(a.path, CALENDAR, ledger=load_ledger(tmp_path))
    assert isinstance(q, Quarantine) and q.finding == Finding.IMPORTER_DEFECT
    with pytest.raises(ValueError):
        publish(tmp_path / "bad", [a], tmp_path)


def test_invalid_directory_duplicates_and_changed_ledger_fail_closed(tmp_path, monkeypatch):
    a, _ = inventory(tmp_path, sources(tmp_path))
    entry = approval(a)
    with pytest.raises(InvalidReview):
        load_ledger(tmp_path)
    write_review(tmp_path, entry, entry | dict(status="unresolved"))
    with pytest.raises(InvalidReview):
        load_ledger(tmp_path)
    write_review(tmp_path, entry)
    original = market_archive._build

    def revoke(*args, **kwargs):
        raw = original(*args, **kwargs)
        write_review(tmp_path, entry | dict(status="rejected"))
        return raw

    monkeypatch.setattr(market_archive, "_build", revoke)
    with pytest.raises(InvalidReview):
        publish(tmp_path / "changed", [a], tmp_path)


def test_unassigned_and_excluded_months_and_cross_period_moves_are_blocked(tmp_path):
    a, b = inventory(tmp_path, sources(tmp_path))
    write_review(tmp_path, approval(b, 4) | dict(verified_stamp_utc="2024-02-05T05:02:29Z"))
    with pytest.raises(ValueError, match="access boundary"):
        publish(tmp_path / "cross", [a, b], tmp_path)
    defect = Quarantine("invalid-value", b.sha256, 4, source_rows=b.rows).confirm_vendor_defect(
        b.sha256
    )
    exclusion = Absence(b.month, defect, "fixture", "e" * 64)
    for i, missing in enumerate([Absence(b.month), replace(b, exclusion=exclusion)]):
        with pytest.raises(InvalidReview):
            publish(tmp_path / f"bad-{i}", [a, missing], tmp_path)


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
def test_reviewed_correction_registers_a_distinct_readable_version(tmp_path, media):
    home = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        policy = ReadPolicy(PLAN.revision, *PLAN.periods)
        runtime.write("settings.json", cfg | {"market_policy": asdict(policy)})
        items = inventory(tmp_path, sources(tmp_path))
        original = market_archive.publish_archive(PLAN, items)
        review = tmp_path / "patch"
        write_review(review, approval(items[1]))
        changed = market_archive.publish_archive(PLAN, items, patch_dir=review, workers=2)
        assert original != changed == market_archive.publish_archive(PLAN, items, patch_dir=review)
        status = cli("start")
        with channel(cfg["port"]) as conn:
            headers = metadata() + (("x-pythia-launch", status["launch"]),)
            reader = api.MarketDataStub(conn)
            for version, price in ((original, 13000), (changed, 19234), (original, 13000)):
                data = reader.ReadBars(
                    bars(version, "review-" + str(price)), metadata=headers, timeout=5
                )
                bar = data.series[0].bars[0]
                assert bar.quote_count == 5 and bar.bid.high == price
    finally:
        cleanup(home, DB)
