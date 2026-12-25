"""Resolve synthetic catalogs repeatedly across one page and independent calls."""

import hashlib
import json
from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest
from test_market_access import CALENDAR, END, OPEN, REQUEST, SPLIT
from test_market_access import host as host

from backend.adapters import market_store
from backend.domain.errors import CancelledRead, ReadDenied, UnknownDataset
from backend.domain.exposure import Period
from backend.domain.market_access import Permit
from backend.domain.market_bars import PERIOD_IDS
from backend.domain.market_replay import MonthSlice
from backend.domain.market_time import AVAILABILITY_RULE
from backend.research_engine.market_reader import MarketReader


def manifest(**changes):
    meta = dict(
        schema=1,
        kind="synthetic-fx",
        calendar=CALENDAR.identity,
        availability=AVAILABILITY_RULE,
        revision=SPLIT.revision,
        instrument=REQUEST.instrument,
        periods={k: asdict(p) for k, p in zip(PERIOD_IDS, SPLIT.periods, strict=True)},
        price_scale=4,
        months=[dict(start_us=OPEN, end_us=END, disposition="missing")],
        files=[dict(period_id="validation")],
    )
    raw = json.dumps(meta | changes).encode()
    return hashlib.sha256(raw).hexdigest(), REQUEST.instrument, SPLIT.revision, raw


@pytest.fixture
def catalog(tmp_path, monkeypatch, host):
    gate, local, _, policy = host
    store = market_store.MarketStore(tmp_path, CALENDAR.identity)
    gate.resolve = store.resolve
    monkeypatch.setattr(market_store, "policy", policy)
    db = Mock()
    db.info.port = 5432
    connect = Mock(return_value=db)
    monkeypatch.setattr(market_store, "_connection", connect)
    monkeypatch.setattr(
        market_store.runtime,
        "read",
        lambda _: dict(database="research_v2", phase="active", pgport=5432),
    )
    monkeypatch.setattr(market_store.schema, "version", Mock())
    row = manifest()
    proof = (*row[:3], bytes.fromhex(row[0]))
    login = ("pythia_app", "research_v2")
    reader = MarketReader(gate, store.catalog, store.open, market_store.CatalogRead)
    return reader, replace(REQUEST, version=row[0]), connect, db, proof, row, login, local, store


def test_each_page_rechecks_without_full_transfer_or_shared_handle(catalog):
    reader, query, connect, db, proof, row, login, _, _ = catalog
    db.execute.return_value.fetchone.side_effect = [proof, row, login, proof, login, proof]
    reader.read(query, b"", Mock())
    assert connect.call_count == db.close.call_count == 1
    assert sum(c.kwargs.get("binary", False) for c in db.execute.call_args_list) == 4
    second = Mock()
    second.info.port = 5432
    connect.return_value = second
    second.execute.return_value.fetchone.side_effect = [proof, login, None]
    with pytest.raises(UnknownDataset):
        reader.read(query, b"", Mock())
    assert connect.call_count == 2 and second.close.call_count == 1


@pytest.mark.parametrize("failure", ["open", "delivery", "cancel", "cold"])
def test_fail_closed_and_release_connection(catalog, failure):
    reader, query, _, db, proof, row, login, local, _ = catalog
    changed = (*proof[:3], b"x" * 32)
    replies = {
        "cold": [proof, (*row[:3], row[3] + b" ")],
        "open": [proof, row, login, changed],
        "delivery": [proof, row, login, proof, login, changed],
        "cancel": [proof, row, login, proof, login, CancelledRead()],
    }
    db.execute.return_value.fetchone.side_effect = replies[failure]
    with pytest.raises(CancelledRead if failure == "cancel" else ReadDenied):
        reader.read(query, b"", Mock())
    assert db.close.call_count == 1 and not reader._cache
    assert len(local.items) == int(failure != "cancel")


def test_project_only_immutable_development_coverage():
    matched = market_store._offer(manifest(), SPLIT, CALENDAR.identity)
    projection = market_store._project(SPLIT, *matched)
    assert projection.records == ()
    for period in (Period(OPEN, END - 1), Period(OPEN + 1, END)):
        assert projection.coverage(period) == (MonthSlice(period, "missing"),)


def test_warm_projection_requires_the_entire_policy_and_current_calendar(catalog):
    reader, query, _, db, proof, row, login, _, store = catalog
    policy = reader.access.policy
    call = market_store.CatalogRead(lambda: None)
    try:
        db.execute.return_value.fetchone.side_effect = [proof, row, login, proof]
        scope = store.resolve(query.version, query.instrument, call)
        permit = Permit("desktop", "launch", query, query.period, scope)
        # Withdraw approval while open waits for the fresh digest.
        policy.side_effect = [SPLIT, None]
        with pytest.raises(ReadDenied):
            store.open(permit, call)
        policy.side_effect = None
        changed = replace(SPLIT.validation, start_us=END + 1)
        policy.return_value = replace(SPLIT, validation=changed)
        db.execute.return_value.fetchone.side_effect = [login, proof, row]
        with pytest.raises(ValueError, match="Ineligible"):
            store.resolve(query.version, query.instrument, call)
        policy.return_value = SPLIT
        store.calendar_id = "different"
        db.execute.return_value.fetchone.side_effect = [login, proof, row]
        with pytest.raises(ValueError, match="Ineligible"):
            store.resolve(query.version, query.instrument, call)
    finally:
        call.close()


def test_cache_limits_keep_large_projections_usable_without_retaining_them(catalog):
    _, _, _, db, _, _, login, _, store = catalog
    call = market_store.CatalogRead(lambda: None)
    try:
        for i in range(9):
            row = manifest(price_scale=i)
            proof = (*row[:3], bytes.fromhex(row[0]))
            db.execute.return_value.fetchone.side_effect = ([login] if i else []) + [proof, row]
            assert store.resolve(row[0], row[1], call)
        assert len(store._metadata) == 8
        assert manifest(price_scale=0)[0] not in {k[0] for k in store._metadata}
        months = [
            dict(start_us=OPEN + i, end_us=OPEN + i + 1, disposition="missing") for i in range(2049)
        ]
        large = manifest(months=months)
        proof = (*large[:3], bytes.fromhex(large[0]))
        db.execute.return_value.fetchone.side_effect = [login, proof, large]
        assert store.resolve(large[0], large[1], call)
        assert large[0] not in {k[0] for k in store._metadata}
    finally:
        call.close()
