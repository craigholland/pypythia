"""Adversarial checks of the read boundary, independent of price calculations."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from test_exposure import Local

from backend.adapters.development_files import FileRecord, development_file
from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.errors import ExposureFailure, ReadDenied, StaleRead, UnknownDataset
from backend.domain.exposure import Period, Reason
from backend.domain.market_access import Development, ReadPolicy, Selection
from backend.domain.market_time import AVAILABILITY_RULE, Timeframe
from backend.research_engine.exposure import Exposure
from backend.research_engine.market_access import MarketAccess, Slice

OPEN = 1704664800000000  # Sunday 17:00 in New York
HOUR = 3600_000_000
END = OPEN + 2 * HOUR + 1
SPLIT = ReadPolicy(
    "split",
    Period(OPEN, END),
    Period(END, END + HOUR),
    Period(END + HOUR, END + 2 * HOUR),
    Period(END + 2 * HOUR, END + 3 * HOUR),
)
REQUEST = Selection(
    "seek",
    "a" * 64,
    "EURUSD",
    "split",
    Period(OPEN, OPEN + HOUR),
    12,
    (Timeframe.HOUR,),
    (OPEN + 1, 2**53 + 3),
)
CLOSED = replace(REQUEST, period=Period(END, END + 1), cursor=None, clocks=())
CALENDAR = load_fx_calendar()
DEVELOPMENT = Development(
    REQUEST.version,
    "EURUSD",
    "split",
    SPLIT.development,
    CALENDAR.identity,
    AVAILABILITY_RULE,
    "development",
    "development",
)


@pytest.fixture
def host():
    local = Local()
    policy = Mock(return_value=SPLIT)
    resolve = Mock(return_value=DEVELOPMENT)
    gate = MarketAccess(
        "desktop",
        "launch",
        CALENDAR,
        policy,
        resolve,
        Exposure(local, None),
        lambda: 111,
        lambda key: local.items[key].occurred_us if key in local.items else None,
    )
    return gate, local, resolve, policy


def page(permit, index):
    return Slice(index, permit.selection.cursor, more=index == 0)


@pytest.mark.parametrize(
    "request_case,reason",
    [
        (CLOSED, Reason.VALIDATION),
        (replace(CLOSED, period=Period(END + HOUR, END + HOUR + 1)), Reason.PROTECTED),
        (replace(CLOSED, period=Period(END + 3 * HOUR, END + 4 * HOUR)), Reason.UNKNOWN),
        (replace(REQUEST, clocks=(Timeframe.WEEK,)), Reason.MIXED),
        (
            replace(REQUEST, period=Period(END - 1, END), clocks=(Timeframe.FIVE_MINUTES,)),
            Reason.MIXED,
        ),
        (replace(REQUEST, support=(Period(OPEN - 1, OPEN),)), Reason.MIXED),
        (replace(REQUEST, support=(Period(END - 1, END + 1),)), Reason.MIXED),
        (replace(REQUEST, period=Period(OPEN, END + 1), advance=True), Reason.MIXED),
        (replace(REQUEST, cursor=(END, 0)), Reason.MIXED),
        (replace(REQUEST, period=Period(-(2**63), OPEN)), Reason.UNKNOWN),
    ],
)
def test_scope_before_lookup_retry_or_cache(host, request_case, reason):
    gate, local, resolve, _ = host
    token = gate.read(REQUEST, b"", page).continuation
    resolve.reset_mock()
    fetch = Mock()
    for _ in range(2):
        with pytest.raises(ReadDenied) as error:
            gate.read(replace(request_case, version="unknown", revision="stale"), token, fetch)
        assert not str(error.value)
    assert not resolve.called and not fetch.called
    (event,) = local.snapshot().events
    assert event.reason is reason and not local.snapshot().opened(event.period)


def test_whole_interval_even_if_weekly_file_omitted(host):
    gate, local, _, _ = host
    with pytest.raises(ReadDenied):
        gate.read(replace(REQUEST, clocks=tuple(Timeframe)), b"", page)
    assert local.snapshot().events[0].period == Period(OPEN, OPEN + 120 * HOUR)


def test_unavailable_or_changed_policy_before_delivery(host):
    gate, local, resolve, policy = host
    policy.return_value = None
    with pytest.raises(ReadDenied):
        gate.read(REQUEST, b"", page)
    assert not resolve.called and local.snapshot().events[0].reason is Reason.UNKNOWN
    policy.return_value = SPLIT

    def revoke(permit, index):
        policy.return_value = replace(SPLIT, development=Period(OPEN, OPEN + 2))
        return page(permit, index)

    with pytest.raises(ReadDenied):
        gate.read(REQUEST, b"", revoke)


def test_observation_and_file_identity(host):
    gate, local, resolve, policy = host
    resolve.return_value = None
    with pytest.raises(UnknownDataset):
        gate.read(REQUEST, b"", page)
    with pytest.raises(StaleRead):
        gate.read(replace(REQUEST, revision="stale"), b"", page)
    assert not local.items
    fetch = Mock()
    for mismatch in [
        dict(version="other"),
        dict(access="protected"),
        dict(period_id="protected-1"),
        dict(period=SPLIT.validation),
        dict(instrument="USDJPY"),
        dict(calendar="other"),
        dict(availability="later"),
        dict(revision="old"),
    ]:
        resolve.return_value = replace(DEVELOPMENT, **mismatch)
        with pytest.raises(ReadDenied):
            gate.read(REQUEST, b"", fetch)
    assert not fetch.called


def test_continuations_and_retry_bind_every_input(host):
    gate, local, _, _ = host
    query = replace(REQUEST, clocks=(Timeframe.HOUR, Timeframe.FIVE_MINUTES))
    first = gate.read(query, b"", page)
    assert gate.read(query, b"", page) == first
    last = gate.read(query, first.continuation, page)
    assert last.snapshot == first.snapshot and not last.continuation
    assert gate.read(query, first.continuation, page) == last
    fetch = Mock()
    for bad in (
        dict(cursor=(OPEN, 7)),
        dict(advance=True),
        dict(clocks=query.clocks[::-1]),
        dict(request_id="new"),
        dict(limit=3),
        dict(period=Period(OPEN + 1, OPEN + HOUR)),
    ):
        with pytest.raises(StaleRead):
            gate.read(replace(query, **bad), first.continuation, fetch)
    with pytest.raises(StaleRead):
        gate.read(query, b"unrecognized", fetch)
    assert not fetch.called and not local.items


def test_step_cannot_skip_past_range_or_change_across_pages(host):
    gate, _, _, _ = host
    query = replace(REQUEST, advance=True)
    first = gate.read(query, b"", lambda *_: Slice(0, (OPEN + 2, 7), True))
    for changed in [(OPEN, 0), (OPEN + 3, 7), (OPEN + HOUR, 0)]:
        with pytest.raises(StaleRead):
            gate.read(query, first.continuation, lambda *_, changed=changed: Slice(1, changed))


def test_two_windows_and_seeking_bypass_stalled_writer(host, monkeypatch):
    gate, local, _, _ = host
    entered, release = Event(), Event()

    def stall(event):
        entered.set()
        assert release.wait(10)
        raise ExposureFailure

    monkeypatch.setattr(local, "append", stall)
    cache = {}

    def read(query):
        def fetch(permit, index):
            return cache.setdefault(permit, page(permit, index))

        return gate.read(query, b"", fetch)

    with ThreadPoolExecutor(max_workers=3) as pool:
        denied = pool.submit(read, CLOSED)
        try:
            assert entered.wait(3)
            left = pool.submit(read, REQUEST)
            right = pool.submit(read, replace(REQUEST, request_id="window2", cursor=(OPEN + 2, 0)))
            assert left.result(timeout=2) == pool.submit(read, REQUEST).result(timeout=2)
            assert right.result(timeout=2).snapshot != left.result().snapshot
            assert len(cache) == 2 and not denied.done()
        finally:
            release.set()
        with pytest.raises(ReadDenied):
            denied.result(timeout=2)
    assert not local.items


def test_file_denial_never_delivers_a_page_and_records_once(host):
    gate, local, _, _ = host
    fetch = Mock(side_effect=ReadDenied("private path"))
    for _ in range(2):
        with pytest.raises(ReadDenied) as denied:
            gate.read(REQUEST, b"", fetch)
        assert not str(denied.value)
    (refusal,) = local.snapshot().events
    assert refusal.reason == Reason.UNKNOWN


def test_retry_after_eviction_uses_original_time(host):
    gate, local, _, _ = host
    gate.now_us = iter(range(2000)).__next__
    append = Mock(wraps=local.append)
    local.append = append
    for i in [*range(1025), 0]:
        with pytest.raises(ReadDenied):
            gate.read(replace(CLOSED, request_id=str(i)), b"", page)
    assert len(local.items) == 1025
    assert append.call_args_list[0] == append.call_args_list[-1]


def test_changed_version_cannot_probe_catalog_with_continuation(host):
    gate, _, resolve, _ = host
    token = gate.read(REQUEST, b"", page).continuation
    resolve.reset_mock()
    resolve.return_value = None
    with pytest.raises(StaleRead):
        gate.read(replace(REQUEST, version="missing"), token, page)
    assert not resolve.called


def test_digest_error_is_a_durable_refusal(host, tmp_path, monkeypatch):
    gate, local, _, _ = host
    folder = tmp_path / "Markets" / REQUEST.version / "development"
    folder.mkdir(parents=True)
    path = folder / "ticks-202401.parquet"
    path.write_bytes(b"synthetic")
    record = FileRecord(
        REQUEST.version,
        "EURUSD",
        "development",
        "development",
        SPLIT.development,
        path.name,
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    monkeypatch.setattr(
        hashlib, "file_digest", Mock(side_effect=OSError("private verification error"))
    )

    def fetch(permit, index):
        with development_file(tmp_path, permit, record):
            pytest.fail()

    for _ in range(2):
        with pytest.raises(ReadDenied):
            gate.read(REQUEST, b"", fetch)
    assert len(local.items) == 1


def test_separate_files_and_no_aliases(host, tmp_path, monkeypatch):
    gate, _, _, _ = host
    folder = tmp_path / "Markets" / REQUEST.version / "development"
    folder.mkdir(parents=True)
    path = folder / "ticks-202401.parquet"
    path.write_bytes(b"synthetic")
    record = FileRecord(
        REQUEST.version,
        "EURUSD",
        "development",
        "development",
        SPLIT.development,
        path.name,
        hashlib.sha256(path.read_bytes()).hexdigest(),
    )

    def fetch(permit, index):
        with development_file(tmp_path, permit, record) as stream:
            assert stream.read() == b"synthetic"
        with monkeypatch.context() as restricted:
            restricted.setattr(
                Path, "open", Mock(side_effect=AssertionError("opened restricted file"))
            )
            for change in (
                dict(access="validation"),
                dict(period_id="protected-2"),
                dict(name="../validation/ticks-202401.parquet"),
                dict(bounds=SPLIT.validation),
                dict(version="b" * 64),
                dict(instrument="EURGBP"),
            ):
                with pytest.raises(ReadDenied):
                    with development_file(tmp_path, permit, replace(record, **change)):
                        pytest.fail()
            (tmp_path / "alias").hardlink_to(path)
            with pytest.raises(ReadDenied):
                with development_file(tmp_path, permit, record):
                    pytest.fail()
        return page(permit, index)

    gate.read(REQUEST, b"", fetch)
