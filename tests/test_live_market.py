"""Exercise the real Rust client against isolated synthetic TLS peers."""

import json
import os
import subprocess
from pathlib import Path

import grpc
import pytest
from google.protobuf.json_format import ParseDict
from test_live import cli, webview
from test_live import live as live

from backend.adapters.native import take_lock
from backend.adapters.rpc import authenticate, require_metadata, serve
from backend.adapters.runtime import read, write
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
        self.check(context, request, CASES["quality"])
        return ParseDict(CASES["quality"]["response"], market.QualityPage())

    def ReadBars(self, request, context):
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
        finally:
            server.stop(0).wait()
            write("state.json", saved)
