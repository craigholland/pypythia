"""Exercise the real Rust client against isolated synthetic TLS peers."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import grpc
import pytest
from google.protobuf.json_format import ParseDict
from test_live import cli, webview
from test_live import live as live

from backend.adapters import exposure
from backend.adapters.market_calendar import load_fx_calendar
from backend.adapters.native import take_lock
from backend.adapters.rpc import authenticate, channel, metadata, require_metadata, serve
from backend.adapters.runtime import read, write
from backend.api.market_access import guarded_page
from backend.domain.exposure import Period, Reason
from backend.domain.market_access import ReadPolicy
from backend.research_engine.exposure import Exposure
from backend.research_engine.market_access import MarketAccess
from pythia_api.v1 import market_pb2 as market
from pythia_api.v1 import market_pb2_grpc as rpc
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="isolated TLS host")
CASES = json.loads(Path("contracts/fixtures/market-reads.json").read_bytes())
LAUNCH = "a" * 32


def probe(error=None):
    result = subprocess.run(
        ["cargo", "run", "--locked", "--offline", "--quiet", "--example", "market_contract"],
        capture_output=True,
        timeout=120,
        text=True,
    )
    if error:
        assert result.returncode and not result.stdout and error in result.stderr
        assert "server-only" not in result.stderr
        return
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


class Peer(api.PlatformServicer, rpc.MarketDataServicer):
    mode = "legacy"

    def __init__(self):
        self.calls = []

    def GetHealth(self, request, context):
        authenticate(context)
        features = ["diagnostic"]
        if self.mode != "legacy":
            features.append("market_snapshot_v1")
        return pb.Health(contract_major=1, launch=LAUNCH, features=features)

    def check(self, context, request, case):
        authenticate(context)
        require_metadata(
            context, "x-pythia-launch", LAUNCH.encode(), grpc.StatusCode.FAILED_PRECONDITION
        )
        self.calls.append(request.page.request_id)
        assert request == ParseDict(case["request"], type(request)())

    def ListDatasets(self, request, context):
        self.check(context, request, CASES["catalog"])
        if self.mode == "unsupported":
            context.abort(grpc.StatusCode.UNIMPLEMENTED, "server-only")
        return ParseDict(CASES["catalog"]["response"], market.DatasetPage())

    def InspectQuality(self, request, context):
        if self.mode == "inspection":
            return guarded_page(
                self.access, request, context, self.fetch, supporting_ranges=self.support
            )
        self.check(context, request, CASES["quality"])
        return ParseDict(CASES["quality"]["response"], market.QualityPage())

    def ReadBars(self, request, context):
        if self.mode == "guard":
            return guarded_page(self.access, request, context, self.fetch)
        name = request.page.request_id
        if name == "paged":
            name = "page2" if request.page.continuation else "page1"
        case = CASES["reads"][name]
        self.check(context, request, case)
        page = ParseDict(case["response"], market.BarPage())
        if name == "page2":
            if self.mode == "mixed":
                page.page.snapshot_id = "different"
            if self.mode == "refused":
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "server-only")
        return page


def test_market_transport_and_legacy_isolation(live):
    # A platform-only server must remain usable with the new desktop and CLI.
    original = cli("start")
    if "market_snapshot_v1" not in original["features"]:
        probe("Markets unavailable")
    assert webview()["launch"] == original["launch"]
    assert cli("events")["next"]["generation"]
    assert cli("diagnose", "legacy-market")["row_count"] == 65536
    assert cli("status")["launch"] == original["launch"]
    cli("stop")
    saved = read("state.json")

    def register(peer, server):
        api.add_PlatformServicer_to_server(peer, server)
        rpc.add_MarketDataServicer_to_server(peer, server)

    peer = Peer()
    with take_lock("supervisor"), take_lock("backend"):
        server = serve(peer, register, read("settings.json")["port"])
        try:
            write("state.json", dict(state="running", launch=LAUNCH))
            probe("Markets unavailable")
            assert not peer.calls
            peer.mode = "unsupported"
            probe("Markets unavailable")
            assert peer.calls == ["catalog"]
            peer.mode = "supported"
            data = probe()
            assert peer.calls[1:] == ["catalog", "quality", "six", "step", "step", "paged", "paged"]
            assert data["catalog"][0]["entries"][0]["key"] == data["quality"][0]["key"]
            assert (
                data["six"][0]["query"]["timeframes"]
                == CASES["reads"]["six"]["request"]["query"]["timeframes"]
            )
            assert data["step"][0]["cursor"]["sourceSequence"] == "9007199254740993"
            first, last = data["page1"]
            assert first["page"]["next"] == last["page"]["request"]["continuation"]
            assert first["series"][0]["bars"][1]["spread"]["close"] == "0"
            peer.mode = "mixed"
            probe("snapshot expired")
            peer.mode = "refused"
            probe("Market read refused")
            exercise_denials(peer)
        finally:
            server.stop(0).wait()
            write("state.json", saved)


def exercise_denials(peer):
    # Deliberately misalign the development cutoff with the published example week.
    query = ParseDict(CASES["reads"]["six"]["request"], market.ReadBarsRequest())
    edge = query.query.range.start_utc_us + 1
    policy = ReadPolicy(
        query.query.policy_revision,
        Period(edge - 1, edge),
        Period(edge, edge + 1),
        Period(edge + 1, edge + 2),
        Period(edge + 2, query.query.range.end_utc_us),
    )
    resolve = Mock()
    peer.fetch = Mock()
    peer.access = MarketAccess(
        "desktop",
        LAUNCH,
        load_fx_calendar(),
        lambda: policy,
        resolve,
        Exposure(exposure, None),
        lambda: 123,
        exposure.observed_us,
    )
    peer.mode = "guard"
    before = set(exposure.snapshot().events)
    probe("Market read refused")
    credentials = metadata() + (("x-pythia-launch", LAUNCH),)
    with channel(read("settings.json")["port"]) as link:
        client = rpc.MarketDataStub(link)
        for _ in range(2):
            with pytest.raises(grpc.RpcError) as denied:
                client.ReadBars(query, metadata=credentials, timeout=5)
            assert denied.value.code() == grpc.StatusCode.PERMISSION_DENIED
            assert denied.value.details() == "Market read refused"
            assert not denied.value.trailing_metadata()
        (refusal,) = set(exposure.snapshot().events) - before
        assert refusal.reason is Reason.MIXED
        with pytest.raises(grpc.RpcError) as unauthorized:
            client.ReadBars(query, timeout=5)
        assert unauthorized.value.code() == grpc.StatusCode.UNAUTHENTICATED
        query.query.cursor.ClearField("source_sequence")
        with pytest.raises(grpc.RpcError) as shape:
            client.ReadBars(query, metadata=credentials, timeout=5)
        assert shape.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        peer.mode = "inspection"
        peer.support = None
        inspection = ParseDict(CASES["quality"]["request"], market.InspectQualityRequest())
        inspection.range.start_utc_us = edge
        inspection.range.end_utc_us = edge + 1
        with pytest.raises(grpc.RpcError) as quality:
            client.InspectQuality(inspection, metadata=credentials, timeout=5)
        assert quality.value.code() == grpc.StatusCode.PERMISSION_DENIED
        assert quality.value.details() == "Market read refused"
        inspection.page.request_id = "authorized-range-unsafe-support"
        inspection.range.start_utc_us = edge - 1
        inspection.range.end_utc_us = edge
        peer.support = lambda _: (Period(edge, edge + 1),)
        with pytest.raises(grpc.RpcError) as warmup:
            client.InspectQuality(inspection, metadata=credentials, timeout=5)
        assert warmup.value.code() == grpc.StatusCode.PERMISSION_DENIED

        def earlier(selection):
            epoch = datetime(1970, 1, 1, tzinfo=UTC)
            start = epoch + timedelta(microseconds=selection.period.start_us)
            warmup = start - timedelta(hours=1)
            return (
                Period((warmup - epoch) // timedelta(microseconds=1), selection.period.start_us),
            )

        peer.support = earlier
        inspection.page.request_id = "unrepresentable-support"
        inspection.range.start_utc_us = -(2**63)
        inspection.range.end_utc_us = -(2**63) + 1
        for _ in range(2):
            with pytest.raises(grpc.RpcError) as overflow:
                client.InspectQuality(inspection, metadata=credentials, timeout=5)
            assert overflow.value.code() == grpc.StatusCode.PERMISSION_DENIED
            assert overflow.value.details() == "Market read refused"
    events = set(exposure.snapshot().events) - before
    assert len(events) == 4 and {e.reason for e in events} == {
        Reason.MIXED,
        Reason.VALIDATION,
        Reason.UNKNOWN,
    }
    assert all(exposure.observed_us(e.event_id) == e.occurred_us for e in events)
    assert not peer.fetch.called and not resolve.called
