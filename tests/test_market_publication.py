"""Read back real Parquet bytes from synthetic C2 sources independently of the catalog."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, localcontext
from zipfile import ZipFile

import pyarrow.parquet as pq
import pytest

from backend.adapters import market_catalog
from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.exposure import Period
from backend.domain.market_bars import Publication, micros, scaled
from backend.domain.market_quotes import Finding, Quarantine
from backend.domain.market_time import SourceTime, Timeframe
from backend.market_data.histdata import Month, read_month
from backend.market_publication import Absence, _build

CALENDAR = load_fx_calendar()


def at(stamp):
    return micros(SourceTime(datetime.fromisoformat(stamp), 0).position(0).available_at)


MARKS = list(
    map(
        at,
        [
            "2024-01-01",
            "2024-02-05 00:02:30",
            "2024-02-05 00:08:00",
            "2024-02-05 00:12:30",
            "2024-06-01",
        ],
    )
)
PLAN = Publication(
    "EURUSD",
    "reviewed-synthetic-v1",
    tuple(Period(a, b) for a, b in zip(MARKS, MARKS[1:], strict=False)),
    4,
)


def monthly(tmp_path, month, data):
    path = tmp_path / f"HISTDATA_COM_ASCII_EURUSD_T_{month}.zip"
    with ZipFile(path, "w") as f:
        f.writestr(f"EURUSD_{month}.csv", data)
    result = read_month(path, CALENDAR)
    assert isinstance(result, Month)
    return result


def sources(tmp_path):
    return [
        monthly(
            tmp_path,
            "202401",
            "20240131 235959,1.2000,1.2002,0\n"
            "20240131 235959,1.2000,1.2002,0\n"
            "20240131 235958,1.1000,1.1007,1.50\n",
        ),
        monthly(
            tmp_path,
            "202402",
            "20240201 000000,1.3005,1.3000,0\n"
            "20240201 000000,1.2000,1.2000,0\n"
            "20240205 000229,1.7001,1.7000,0\n"
            "20240205 000230,1.7001,1.7000,0\n"
            "20240205 000800,1.8001,1.8000,0\n"
            "20240205 001230,1.9001,1.9000,0\n"
            "20240210 120000,1.9001,1.9000,0\n",
        ),
    ]


def staged(tmp_path, items, plan=PLAN, name="first"):
    folder = tmp_path / name
    folder.mkdir()
    raw = _build(folder, plan, CALENDAR, items)
    (folder / "manifest.json").write_bytes(raw)
    market_catalog._verify(folder, raw)
    return folder, json.loads(raw)


def rows(folder, meta, period, kind):
    result = []
    for f in meta["files"]:
        if f["period_id"] == period and f["name"].startswith(kind):
            data = folder / period / f["name"]
            assert hashlib.sha256(data.read_bytes()).hexdigest() == f["sha256"]
            table = pq.read_table(data)
            assert table.column_names == meta["columns"][kind]
            assert table.num_rows == f["rows"]
            result += table.to_pylist()
    return result


def test_lossless_partitioned_ticks_and_six_clocks(tmp_path):
    items = sources(tmp_path)
    folder, meta = staged(tmp_path, items)
    assert meta["price_scale"] == 4 and meta["rows"] == 10
    assert meta["months"][0]["quality"]["decoded_sha256"] == items[0].quality.decoded_sha256
    assert meta["months"][1]["quality"]["order"] == "ask-first"
    assert meta["months"][1]["quality"]["coverage"]["outside_session"] == 1
    assert meta["months"][1]["quality"]["coverage"]["gaps"]
    all_ticks = []
    for period, bounds in meta["periods"].items():
        ticks = rows(folder, meta, period, "ticks")
        assert ticks and all(
            bounds["start_us"] <= t["available_us"] < bounds["end_us"] for t in ticks
        )
        all_ticks += ticks
        for bar in rows(folder, meta, period, "bars"):
            assert bounds["start_us"] <= bar["start_us"] < bar["end_us"] <= bounds["end_us"]
            assert bar["available_us"] == bar["end_us"] and bar["available_sequence"] == 0
    assert sorted(t["source_sequence"] for t in all_ticks) == list(range(10))
    ticks = rows(folder, meta, "development", "ticks")
    assert [t["source_row"] for t in ticks] == [1, 2, 3, 1, 2, 3]
    assert ticks[1]["exact_duplicate"] and ticks[1]["raw_timestamp"] == "20240131 235959"
    assert (
        ticks[2]["volume"] == "1.50" and ticks[3]["source_sha256"] == items[1].quality.source_sha256
    )
    bars = rows(folder, meta, "development", "bars")
    assert {b["timeframe"] for b in bars} == set(Timeframe)
    (weekly,) = [b for b in bars if b["timeframe"] == "1W"]
    assert weekly["quote_count"] == 5
    assert weekly["coverage"] == "partial"

    def ohlc(side):
        return [weekly[side + "_" + f] for f in ("open", "high", "low", "close")]

    assert ohlc("bid") == [11000, 13000, 11000, 12000]
    assert ohlc("ask") == [11007, 13005, 11007, 12000]
    assert ohlc("spread") == [7, 7, 0, 0]
    assert not any(b["start_us"] <= MARKS[1] - 1 < b["end_us"] for b in bars)
    assert {f["period_id"] for f in meta["files"] if f["access"] == "protected"} == {
        "protected-1",
        "protected-2",
    }


def test_deterministic_identity_declared_scale_and_missing_inputs(tmp_path):
    items = sources(tmp_path)
    _, a = staged(tmp_path, items)
    _, b = staged(tmp_path, items, name="again")
    assert a == b
    _, c = staged(tmp_path, items, replace(PLAN, price_scale=5), "new")
    assert a != c
    with localcontext() as ctx:
        ctx.prec = 2
        assert scaled(Decimal("1.23000"), 4) == 12300
        for value in ("1.00001", "10000000000000000000"):
            with pytest.raises(ValueError):
                scaled(Decimal(value), 4)
    for invalid in [items[::-1], items + [Absence("202404")], items + [Quarantine("bad", None)]]:
        with pytest.raises(ValueError):
            staged(tmp_path, invalid, name=f"invalid-{len(list(tmp_path.iterdir()))}")
    with pytest.raises(ValueError, match="Unassigned"):
        staged(
            tmp_path,
            items,
            replace(PLAN, periods=(Period(MARKS[0], MARKS[1] - 2_000_000), *PLAN.periods[1:])),
            "gap",
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("month", "202402"),
        ("csv_sha256", "a" * 64),
        ("source_sha256", "d" * 64),
        ("decoded_sha256", "b" * 64),
        ("rows", 2),
    ],
)
def test_changed_source_evidence_is_rejected(tmp_path, field, value):
    month = sources(tmp_path)[0]
    with pytest.raises(ValueError, match="Changed"):
        staged(tmp_path, [replace(month, quality=replace(month.quality, **{field: value}))])


def test_coverage_and_duplicate_positions_belong_to_original_snapshot(tmp_path):
    original = monthly(
        tmp_path, "202401", "20240121 170000,1.00,1.01,0\n" * 2 + "20240121 175959,1.20,1.21,0\n"
    )
    q = original.quality
    assert q.coverage.gaps and q.coverage.identical_duplicates == 1
    for i, item in enumerate(
        (
            replace(original, quality=replace(q, coverage=replace(q.coverage, gaps=()))),
            replace(original, _duplicate_offsets=frozenset({0})),
            replace(original, _csv=original._csv.replace(b"\n", b"\r\n")),
        )
    ):
        with pytest.raises(ValueError, match="Changed source snapshot"):
            staged(tmp_path, [item], name=f"changed-{i}")


def test_explicit_dispositions_and_cross_month_coverage(tmp_path):
    defect = Quarantine("bad-record", "e" * 64)
    for bad in (defect, replace(defect, finding=Finding.IMPORTER_DEFECT)):
        with pytest.raises(ValueError):
            Absence("202404", bad, "approval", "f" * 64)
    approved = Absence(
        "202404", defect.confirm_vendor_defect("e" * 64), "synthetic-approval", "f" * 64
    )
    _, meta = staged(tmp_path, [*sources(tmp_path), Absence("202403"), approved])
    first, second = meta["months"][-2:]
    assert first["disposition"] == "missing"
    assert (
        second["disposition"] == "approved-exclusion" and second["defect"]["reason"] == "bad-record"
    )
    assert meta["rows"] == 10 and not any(
        f["name"].startswith("ticks-202404") for f in meta["files"]
    )


def test_multiple_row_groups_survive_order_check(tmp_path):
    item = monthly(tmp_path, "202401", "20240131 235959,1.2000,1.2002,0\n" * 16385)
    folder, meta = staged(tmp_path, [item])
    assert len(rows(folder, meta, "development", "ticks")) == 16385
