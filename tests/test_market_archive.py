"""Exercise the operator's inventory path using only generated ZIPs."""

import hashlib
import json
import os
from dataclasses import asdict, replace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from test_live import cleanup, cli
from test_live_backup import media as media
from test_live_market_reader import bars
from test_live_storage import DB, manage
from test_market_publication import PLAN, sources, staged

from backend import market_archive
from backend.adapters import market_catalog, runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.market_access import ReadPolicy
from backend.domain.market_quotes import Quarantine
from backend.domain.market_time import ARCHIVE_RULE
from backend.exposure import maintain
from backend.market_archive import SurveyedMonth, _archive, publish_archive
from backend.market_publication import Absence
from pythia_api.v1 import market_pb2_grpc as api


def inventory(tmp_path, items):
    return [
        SurveyedMonth(
            m.quality.month,
            next(tmp_path.glob("*" + m.quality.month + ".zip")),
            m.quality.source_sha256,
            m.quality.rows,
        )
        for m in items
    ]


def build(tmp_path, inputs, workers=1):
    stage = tmp_path / f"stage-{len(list(tmp_path.iterdir()))}"
    stage.mkdir()
    raw = _archive(stage, PLAN, inputs, workers)
    (stage / "manifest.json").write_bytes(raw)
    market_catalog._verify(stage, raw)
    return raw


def test_identical_ticks_and_bars_across_parallel_months_and_serial_stream(tmp_path):
    items = sources(tmp_path)
    _, serial = staged(tmp_path, items)
    inputs = inventory(tmp_path, items)
    a = build(tmp_path, inputs, 1)
    b = build(tmp_path, inputs, 2)
    # Winter timestamps agree with the legacy fixture but the rules remain distinct.
    for month in serial["months"]:
        month["quality"]["availability"] = ARCHIVE_RULE
    assert a == b and json.loads(a) == serial | {
        "kind": "histdata-fx",
        "availability": ARCHIVE_RULE,
    }
    assert all(hashlib.sha256(m.path.read_bytes()).hexdigest() == m.sha256 for m in inputs)


def test_drift_invalid_schedules_and_dispositions(tmp_path):
    a, b = inventory(tmp_path, sources(tmp_path))
    for bad in (
        [a, a],
        [b, a],
        [a, Absence("202403")],
        [replace(a, rows=1)],
        [replace(a, sha256="f" * 64)],
        [replace(a, path=b.path)],
        [replace(a, exclusion=Absence(a.month))],
        [replace(a, path=a.path.relative_to(tmp_path))],
        [Absence("202401")],
    ):
        with pytest.raises(ValueError):
            build(tmp_path, bad)
    for count in (False, 0, 25):
        with pytest.raises(ValueError):
            build(tmp_path, [a, b], count)
    b.path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="quarantine"):
        build(tmp_path, [a, b], 2)


def test_only_matching_reviewed_quarantine_can_be_excluded(tmp_path):
    a, b = inventory(tmp_path, sources(tmp_path))
    with ZipFile(b.path, "w") as f:
        f.writestr("EURUSD_202402.csv", "20240201 000001,1,2,0\n20240201 000002,3,2,0\n")
    digest = hashlib.sha256(b.path.read_bytes()).hexdigest()
    b = replace(b, sha256=digest, rows=2)
    defect = Quarantine("mixed-order", digest, 2, source_rows=2).confirm_vendor_defect(digest)
    excluded = Absence(b.month, defect, "reviewed-fixture", "e" * 64)
    for bad in (
        b,
        excluded,
        replace(b, exclusion=excluded, rows=1),
        replace(b, exclusion=excluded, rows=3),
        replace(b, exclusion=replace(excluded, defect=replace(defect, source_rows=3))),
        replace(b, exclusion=replace(excluded, defect=replace(defect, row_number=1))),
        replace(b, exclusion=replace(excluded, month="202403")),
    ):
        with pytest.raises(ValueError):
            build(tmp_path, [a, bad])
    raw = build(tmp_path, [a, replace(b, exclusion=excluded), Absence("202403")])
    meta = json.loads(raw)
    assert meta["rows"] == a.rows
    _, entry, missing = meta["months"]
    assert entry["defect"] == asdict(defect)
    assert entry["defect"]["source_rows"] == 2
    assert (
        entry["approval"] == excluded.approval
        and entry["evidence_sha256"] == excluded.evidence_sha256
    )
    assert [entry["disposition"], missing["disposition"]] == ["approved-exclusion", "missing"]


def test_approval_rechecked_before_commit(tmp_path, monkeypatch):
    approved = ReadPolicy(PLAN.revision, *PLAN.periods)
    monkeypatch.setattr(market_archive, "commit_version", lambda build: build(tmp_path))
    stage = Mock(return_value=b"unregistered")
    monkeypatch.setattr(market_archive, "_archive", stage)
    monkeypatch.setattr(
        market_archive,
        "policy",
        Mock(side_effect=[None, approved, replace(approved, revision="changed")]),
    )
    with pytest.raises(ValueError, match="matching approved"):
        publish_archive(PLAN, [])
    stage.assert_not_called()
    with pytest.raises(ValueError, match="split changed"):
        publish_archive(PLAN, [])
    stage.assert_called_once()


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
def test_archive_registration_retry_and_authenticated_read(tmp_path, media):
    home = tmp_path / "source" / "Runtime"
    try:
        manage("init")
        maintain(media)
        cfg = runtime.read("settings.json")
        approved = ReadPolicy(PLAN.revision, *PLAN.periods)
        runtime.write("settings.json", cfg | {"market_policy": asdict(approved)})
        items = inventory(tmp_path, sources(tmp_path))
        key = publish_archive(PLAN, items, workers=2)
        assert publish_archive(PLAN, items) == key
        status = cli("start")
        with channel(cfg["port"]) as conn:
            headers = metadata() + (("x-pythia-launch", status["launch"]),)
            data = api.MarketDataStub(conn).ReadBars(
                bars(key, "archive"), metadata=headers, timeout=5
            )
            assert data.query.key.version == key and data.series[0].bars[0].quote_count == 5
    finally:
        cleanup(home, DB)
