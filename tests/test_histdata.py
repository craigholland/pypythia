"""Synthetic ZIPs only. Exercise the price-free boundary and immutable row handoff."""

import hashlib
import json
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.market_quotes import Finding, Quarantine, SideOrder
from backend.domain.market_time import AVAILABILITY_RULE, ReplayCursor, Timeframe
from backend.market_data import histdata
from backend.market_data.histdata import Month, read_month
from tools import inspect_month

CALENDAR = load_fx_calendar()
SENTINEL = "9821.67000"
ONE = f"20240701 000000000,{SENTINEL},9900.03,0"
OTHER = "20240701 000000000,7000,9900,0"


def archive(
    root, content, month="202407", *, member=None, note=True, compression=zipfile.ZIP_STORED
):
    path = root / f"HISTDATA_COM_ASCII_ABCXYZ_T_{month}.zip"
    with zipfile.ZipFile(path, "w", compression) as bundle:
        bundle.writestr(member or f"ABCXYZ_{month}.csv", content)
        if note:
            bundle.writestr("contents.txt", "synthetic")
    return path


def accepted(root, content, month="202407", **kwargs):
    result = read_month(archive(root, content, month, **kwargs), CALENDAR)
    assert isinstance(result, Month)
    return result


@pytest.mark.parametrize("last", ["", "\n", "\r\n"])
def test_quarantine_counts_records_beyond_the_first_witness(tmp_path, last):
    text = "20240701 000001,0,1,0\r\n20240701 000002,1,2,0\n20240701 000002,1,2,0"
    q = read_month(archive(tmp_path, text + last), CALENDAR)
    assert isinstance(q, Quarantine)
    assert (q.reason, q.row_number, q.source_rows) == ("invalid-value", 1, 3)


def test_original_bytes_ties_and_repeatable_handoff(tmp_path):
    later = "20240701 000001000,7000,8000,0"
    # The trailing spaces change exact row identity without changing either side.
    padded = later.replace("8000", "8000.00 ")
    lines = [ONE, later, ONE, OTHER, padded, ONE]
    path = archive(tmp_path, "\r\n".join(lines))
    source = path.read_bytes()
    month = read_month(path, CALENDAR)
    assert isinstance(month, Month)
    q = month.quality
    assert q.instrument == "ABCXYZ" and q.month == "202407"
    assert q.source_sha256 == hashlib.sha256(source).hexdigest()
    assert q.csv_sha256 == hashlib.sha256("\r\n".join(lines).encode()).hexdigest()
    assert q.order == SideOrder.BID_FIRST and q.price_scale == 5
    assert q.fractional_digits == 0 and not q.volume_available
    assert q.availability == AVAILABILITY_RULE and q.calendar == CALENDAR.identity
    assert q.rows == 6 and q.timestamp_reversals == 2
    assert (
        q.coverage.tied_groups,
        q.coverage.repeated_timestamps,
        q.coverage.identical_duplicates,
        q.coverage.differing_price_groups,
    ) == (2, 4, 2, 1)
    assert read_month(path, CALENDAR) == month
    assert path.read_bytes() == source
    assert SENTINEL not in repr(month) + repr(asdict(q))
    canonical = "".join(f"{i},{line.replace(' ,', ',')}\n" for i, line in enumerate(lines, 1))
    assert q.decoded_sha256 == hashlib.sha256((canonical + "bid-first").encode()).hexdigest()
    repacked = accepted(tmp_path, "\n".join(lines) + "\n", compression=zipfile.ZIP_DEFLATED)
    assert repacked.quality.source_sha256 != q.source_sha256
    assert repacked.quality.decoded_sha256 == q.decoded_sha256
    assert accepted(tmp_path, "\n".join(reversed(lines))).quality.decoded_sha256 != q.decoded_sha256
    assert accepted(tmp_path, "\n".join(lines[:-1])).quality.decoded_sha256 != q.decoded_sha256
    # The original archive has now been replaced. The verified snapshot still owns its rows.
    rows = tuple(month.rows(91))
    assert len(rows) == 6 and tuple(month.rows(91)) == rows
    assert SENTINEL not in repr(rows)
    assert all(r.source_sha256 == q.source_sha256 and r.fractional_digits == 0 for r in rows)
    assert [r.row_number for r in rows] == list(range(1, 7))
    assert [r.position.sequence for r in rows] == list(range(91, 97))
    assert rows[0].position.available_at == datetime(2024, 7, 1, 5, tzinfo=UTC)
    assert rows[0].raw_timestamp == "20240701 000000000"
    assert rows[0].bid.as_tuple() == Decimal(SENTINEL).as_tuple()
    assert rows[0].ask == Decimal("9900.03") and rows[0].source_volume == 0
    assert [r.row_number for r in rows if r.exact_duplicate] == [3, 6]
    assert [r.row_number for r in rows if r.position <= rows[2].position] == [1, 3]
    with pytest.raises(ValueError):
        list(month.rows(-1))
    with pytest.raises(ValueError):
        next(month.rows(2**64 - 5))
    assert list(month.rows(2**64 - 6))[-1].position.sequence == 2**64 - 1


def test_reversed_file_equal_first_exact_decimals_and_nonzero_volume(tmp_path):
    data = (
        "20240102 120000000,3,3,0\n"
        "20240102 120000001,9007199254740993.1001,9007199254740993.1000,0.0020\n"
        "20240102 120000010, 5, 4 ,0"
    )
    month = accepted(tmp_path, data, "202401", member="DAT_ASCII_ABCXYZ_T_202401.csv", note=False)
    assert month.quality.order == SideOrder.ASK_FIRST
    assert month.quality.volume_available and month.quality.fractional_digits == 3
    assert month.quality.coverage.tied_groups == 0
    first, middle, last = month.rows(0)
    assert first.bid == first.ask == 3
    assert middle.position == ReplayCursor(datetime(2024, 1, 2, 17, 0, 0, 1000, UTC), 1)
    assert middle.bid.as_tuple() == Decimal("9007199254740993.1000").as_tuple()
    assert middle.ask == Decimal("9007199254740993.1001")
    assert middle.source_volume.as_tuple() == Decimal("0.0020").as_tuple()
    assert (last.bid, last.ask) == (4, 5)


def test_day_boundary_reversal_keeps_source_positions_and_prior_bar_readiness(tmp_path):
    data = "20240731 160000000,1,2,0\n20240731 155959000,2,3,0\n20240731 160000000,1,2,0"
    month = accepted(tmp_path, data)
    assert (
        month.quality.timestamp_reversals == 1 and month.quality.coverage.identical_duplicates == 1
    )
    new, old, repeated = month.rows(60)
    assert new.position == ReplayCursor(datetime(2024, 7, 31, 21, tzinfo=UTC), 60)
    assert old.position == ReplayCursor(datetime(2024, 7, 31, 20, 59, 59, tzinfo=UTC), 61)
    assert old.position < new.position < repeated.position
    day = CALENDAR.interval(old.position.available_at, Timeframe.DAY)
    assert day is not None and day.end == new.position.available_at
    assert not day.final_available(old.position, old.position)
    assert day.final_available(new.position, old.position)
    assert not day.final_available(new.position, repeated.position)
    assert day.final_available(repeated.position, repeated.position)


def test_weekend_dst_unexplained_time_and_closed_session_rows(tmp_path):
    data = (
        "20240308 165959,1,2,0\n20240310 160000,1,2,0\n"
        "20240310 160500,1,2,0\n20240310 161001,1,2,0\n"
        "20240316 110000,1,2,0\n20240316 110000,1,2,0\n20240317 161000,1,2,0"
    )
    q = accepted(tmp_path, data, "202403").quality
    assert q.coverage.outside_session == 2
    weekend, unexplained, both, sunday = q.coverage.gaps
    assert weekend.closed == timedelta(hours=47) and not weekend.unexplained
    assert weekend.open_elapsed == timedelta(seconds=1)
    assert unexplained.closed == timedelta() and unexplained.open_elapsed == timedelta(seconds=301)
    assert unexplained.unexplained and both.unexplained and both.closed > timedelta()
    assert sunday.open_elapsed == timedelta(minutes=10) and sunday.unexplained


def test_backward_hour_does_not_create_a_second_hole_or_reorder_rows(tmp_path):
    data = (
        "20241101 152959900,1,2,0\n20241101 143000100,1,2,0\n"
        "20241101 152959900,1,2,0\n20241103 170000000,1,2,0"
    )
    month = accepted(tmp_path, data, "202411")
    first, earlier, repeat, sunday = month.rows(0)
    assert earlier.position < first.position < repeat.position < sunday.position
    assert repeat.exact_duplicate and month.quality.timestamp_reversals == 1
    reversal, weekend = month.quality.coverage.gaps
    assert reversal.before == earlier.position.available_at
    assert reversal.open_elapsed == timedelta(minutes=59, seconds=59, milliseconds=800)
    assert weekend.closed == timedelta(hours=49) and weekend.unexplained


def test_zip_boundary_by_source_month_including_missing_weeks(tmp_path):
    july = accepted(tmp_path, "20240731 235959999,1,2,0")
    august = accepted(tmp_path, "20240801 000000,1,2,0", "202408")
    october = accepted(tmp_path, "20241001 000000,1,2,0", "202410")
    assert july.quality.coverage.last_utc == datetime(2024, 8, 1, 4, 59, 59, 999000, UTC)
    assert july.quality.gap_to(august.quality, CALENDAR) is None
    gap = august.quality.gap_to(october.quality, CALENDAR)
    assert gap is not None and gap.unexplained
    assert gap.closed == timedelta(days=18)
    assert gap.open_elapsed == timedelta(days=43)
    assert next(august.rows(july.quality.rows)).position.sequence == 1
    with pytest.raises(ValueError):
        august.quality.gap_to(july.quality, CALENDAR)


@pytest.mark.parametrize(
    ("data", "reason", "row"),
    [
        ("", "empty", None),
        ("20240701 123456,4,4,0", "ambiguous-order", None),
        (ONE + "\n20240702 123456,3,2,0", "mixed-order", 2),
        (ONE + "\n20240701 123456,0,1,0", "invalid-value", 2),
        (ONE + "\n20240701 123456,-1,1,0", "invalid-value", 2),
        (ONE + "\n20240701 123456,1,2,-1", "invalid-value", 2),
        (ONE + "\n20240701 123456,1,NaN,0", "malformed-row", 2),
        (ONE + "\n20240701 123456,1,2,1e3", "malformed-row", 2),
        (ONE + "\n20240732 123456,1,2,0", "malformed-row", 2),
        (ONE + "\n20240701 1234567,1,2,0", "malformed-row", 2),
        (ONE + "\n20240731 240000000,1,2,0", "malformed-row", 2),
        (ONE + "\n20240801 123456,1,2,0", "wrong-month", 2),
        (ONE + "\n\n", "malformed-row", 2),
        (ONE.encode() + b"\n\xff", "malformed-row", 2),
        (ONE + ",extra", "malformed-row", 1),
    ],
)
def test_quarantine_all_rows_and_sanitize_errors(tmp_path, data, reason, row, capsys):
    path = archive(tmp_path, data)
    q = read_month(path, CALENDAR)
    assert isinstance(q, Quarantine) and q.finding == Finding.UNRESOLVED
    assert (q.row_number, q.reason) == (row, reason)
    assert inspect_month.main([str(path)]) == 1
    output = capsys.readouterr()
    assert not output.err and json.loads(output.out) == asdict(q)
    assert all(
        secret not in output.out + repr(q) for secret in (SENTINEL, str(tmp_path), path.name)
    )
    assert not hasattr(q, "rows")


def test_bad_archives_crc_and_identity(tmp_path):
    for name in (
        "../ABCXYZ_202407.csv",
        "ABCXYZ_202406.csv",
        "ZZZYYY_202407.csv",
        f"{SENTINEL}.csv",
    ):
        result = read_month(archive(tmp_path, ONE, member=name), CALENDAR)
        assert isinstance(result, Quarantine) and result.reason == "archive-layout"
        assert SENTINEL not in repr(result)
    path = archive(tmp_path, ONE, note=False)
    source = path.read_bytes()
    with zipfile.ZipFile(path, "a") as bundle:
        bundle.writestr("DAT_ASCII_ABCXYZ_T_202407.csv", ONE)
    assert read_month(path, CALENDAR).reason == "archive-layout"
    for data in (b"", source[:30], source.replace(b"9821", b"7821")):
        path.write_bytes(data)
        assert read_month(path, CALENDAR).reason == "corrupt-or-unsupported"
    assert read_month(tmp_path / "missing.zip", CALENDAR).reason == "unreadable-source"


def test_archive_limits_and_failed_read_are_price_free(tmp_path, monkeypatch, capsys):
    path = archive(tmp_path, ONE)
    with monkeypatch.context() as patch:
        patch.setattr(histdata, "_MAX_ZIP", path.stat().st_size - 1)
        assert read_month(path, CALENDAR).reason == "archive-size"
    with monkeypatch.context() as patch:
        patch.setattr(histdata, "_MAX_CSV", len(ONE) - 1)
        assert read_month(path, CALENDAR).reason == "archive-layout"
    named = path.rename(tmp_path / f"{SENTINEL}.zip")
    assert inspect_month.main([str(named)]) == 1
    output = capsys.readouterr()
    assert not output.err and SENTINEL not in output.out
    assert json.loads(output.out)["reason"] == "archive-name"


def test_reviewed_finding_and_sanitized_importer_defect(tmp_path, monkeypatch, capsys):
    path = archive(tmp_path, ONE + ",invalid")
    q = read_month(path, CALENDAR)
    with pytest.raises(ValueError):
        q.confirm_vendor_defect("0" * 64)
    confirmed = q.confirm_vendor_defect(hashlib.sha256(path.read_bytes()).hexdigest())
    assert confirmed.finding == Finding.VENDOR_DEFECT and not hasattr(confirmed, "rows")
    assert read_month(path, CALENDAR).finding == Finding.UNRESOLVED

    def fail(*args):
        raise ValueError(f"{path} {SENTINEL}")

    monkeypatch.setattr(histdata, "_validate", fail)
    failure = read_month(path, CALENDAR)
    assert failure.finding == Finding.IMPORTER_DEFECT
    with pytest.raises(ValueError):
        failure.confirm_vendor_defect(q.source_sha256)
    assert inspect_month.main([str(path)]) == 1
    assert json.loads(capsys.readouterr().out) == asdict(failure)
    assert SENTINEL not in repr(failure)
    monkeypatch.setattr(inspect_month, "load_fx_calendar", fail)
    assert inspect_month.main([str(path)]) == 1
    output = capsys.readouterr()
    assert not output.err and SENTINEL not in output.out and path.name not in output.out


def test_command_report_is_repeatable_and_price_free(tmp_path, capsys):
    path = archive(tmp_path, ONE + "\n20240701 010000,1,2,0")
    assert inspect_month.main([str(path)]) == 0
    output = capsys.readouterr()
    assert inspect_month.main([str(path)]) == 0
    assert capsys.readouterr() == output
    report = json.loads(output.out)
    assert report["rows"] == 2 and report["coverage"]["gaps"][0]["unexplained"]
    assert not output.err and SENTINEL not in output.out and path.name not in output.out
