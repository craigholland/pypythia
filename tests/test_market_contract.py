"""Verify the published market vectors against the installed Python codecs."""

import json
from hashlib import sha256
from pathlib import Path

from google.protobuf.json_format import ParseDict

from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as rpc

CASES = json.loads(Path("contracts/fixtures/market-reads.json").read_bytes())


def test_released_wire_stream():
    # Framing and expected digest are the 1.1.0 release's tests/market.json.
    digest = sha256()

    def include(value, cls):
        message = ParseDict(value, cls())
        encoded = message.SerializeToString(deterministic=True)
        assert cls.FromString(encoded) == message
        digest.update(len(encoded).to_bytes(4, "big") + encoded)

    include(CASES["catalog"]["request"], pb.ListDatasetsRequest)
    include(CASES["catalog"]["response"], pb.DatasetPage)
    include(CASES["quality"]["request"], pb.InspectQualityRequest)
    include(CASES["quality"]["response"], pb.QualityPage)
    for _, case in sorted(CASES["reads"].items()):
        include(case["request"], pb.ReadBarsRequest)
        include(case["response"], pb.BarPage)
    for _, case in sorted(CASES["errors"].items()):
        include(case["request"], pb.ReadBarsRequest)
    assert digest.hexdigest() == "f742cbb8176541d8734006c90ed0485f75b49ee91f80933589122ea043e89fdf"


def test_service_exposes_only_the_three_backend_reads():
    paths = {}

    class Channel:
        def unary_unary(self, method, request_serializer, response_deserializer, **kwargs):
            paths[method] = request_serializer, response_deserializer

    rpc.MarketDataStub(Channel())
    assert set(paths) == {
        "/pythia.v1.MarketData/ListDatasets",
        "/pythia.v1.MarketData/InspectQuality",
        "/pythia.v1.MarketData/ReadBars",
    }
    encode, decode = paths["/pythia.v1.MarketData/ReadBars"]
    for case in CASES["reads"].values():
        request = ParseDict(case["request"], pb.ReadBarsRequest())
        page = ParseDict(case["response"], pb.BarPage())
        assert pb.ReadBarsRequest.FromString(encode(request)).query == page.query
        assert decode(page.SerializeToString()).page.request == request.page
        assert [series.timeframe for series in page.series] == list(request.query.timeframes)
        assert page.cursor.HasField("source_sequence")
        if not request.query.advance_one_quote:
            assert page.cursor == request.query.cursor
    assert CASES["reads"]["step"]["response"]["cursor"]["sourceSequence"] == "9007199254740993"
