"""Check the v1 examples against generated codecs without starting a runtime."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from google.protobuf.json_format import Parse

from backend.api.platform import validate_event_request
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


def test_health_rpc_codecs_preserve_catalog_and_optional_samples():
    fixture = Path("contracts/fixtures/health-mixed.json").read_text(encoding="utf-8")
    snapshot = Parse(fixture, pb.Health())
    channel = Mock()
    api.PlatformStub(channel)
    decoders = {
        call.args[0].split("/")[-1]: call.kwargs["response_deserializer"]
        for call in channel.unary_unary.call_args_list
    }
    for rpc in ("GetHealth", "SetGpu"):
        health = decoders[rpc](snapshot.SerializeToString())
        assert health == snapshot
        assert [r.worker_type for r in health.worker_recovery] == ["cpu"]
        assert [
            t.requirements.worker_type
            for t in health.worker_catalog.types
            if t.HasField("recovery")
        ] == ["cpu", "example-batch"]
        assert health.resources.machine.HasField("utilization_percent")
        assert health.resources.machine.utilization_percent == 0
        assert health.resources.machine.HasField("memory_used_bytes")
        assert not health.resources.job.HasField("memory_used_bytes")
        assert not health.resources.HasField("gpu")
        assert health.HasField("event_feed")


def test_absent_capabilities_differ_from_supported_empty_catalog():
    old = pb.Health(contract_major=1)
    for key in ("worker_catalog", "resources", "event_feed"):
        assert not old.HasField(key)
    old.worker_catalog.SetInParent()
    assert pb.Health.FromString(old.SerializeToString()).HasField("worker_catalog")


@pytest.mark.parametrize("limit", [0, 257, 2**32 - 1])
def test_invalid_page_bound(limit):
    with pytest.raises(ValueError, match="limit"):
        validate_event_request(pb.RuntimeEventRequest(limit=limit))


@pytest.mark.parametrize("generation", ["", "A" * 32, "a" * 31, "0" * 33, "x" * 32])
def test_invalid_explicit_cursor(generation):
    request = pb.RuntimeEventRequest(limit=1, after=pb.RuntimeCursor(generation=generation))
    with pytest.raises(ValueError, match="generation"):
        validate_event_request(request)


def test_initial_page_and_exact_resume_cursor():
    validate_event_request(pb.RuntimeEventRequest(limit=256))
    cursor = pb.RuntimeCursor(generation="a" * 32, sequence=2**64 - 1)
    event = pb.RuntimeEvent(sequence=cursor.sequence, severity=998, kind=999)
    page = pb.RuntimeEventPage(events=[event], next=cursor, gap=pb.RuntimeEventPage.GAP_REPLACED)
    decoded = pb.RuntimeEventPage.FromString(page.SerializeToString())
    assert decoded == page
    resume = pb.RuntimeEventRequest(limit=1, after=decoded.next)
    validate_event_request(resume)
    assert resume.after == cursor
