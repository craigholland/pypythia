"""Replay one captured health reply through both real clients on an isolated runtime."""

import math
import os
import time

import pytest
from test_live import cli, wait_until, webview
from test_live import live as live

from backend.adapters.native import take_lock
from backend.adapters.rpc import authenticate, channel, metadata, serve
from backend.adapters.runtime import read, write
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


def _assert_resources(expected, actual):
    """Allow one adjacent float for nonzero utilization across WebView JSON."""
    assert actual.keys() == expected.keys()
    for name, scope in expected.items():
        if scope is None:
            assert actual[name] is None
            continue
        left, right = scope.copy(), actual[name].copy()
        value = left.pop("utilization_percent")
        observed = right.pop("utilization_percent")
        assert left == right
        if value is None:
            assert observed is None
            continue
        assert type(observed) in (int, float)
        if value == 0:
            assert observed == 0
        else:
            assert 0 < observed <= 100
            assert observed == math.nextafter(value, observed)


def test_webview_round_trip_tolerance_is_limited_to_nonzero_utilization():
    def sample(percent, memory="12"):
        return {"machine": {"utilization_percent": percent, "memory_used_bytes": memory}}

    cli_value = sample(12.471655328798185)
    _assert_resources(cli_value, sample(12.471655328798184))
    with pytest.raises(AssertionError):
        _assert_resources(cli_value, sample(12.47165532879818))
    with pytest.raises(AssertionError):
        _assert_resources(cli_value, sample(12.471655328798184, "13"))
    with pytest.raises(AssertionError):
        _assert_resources(sample(0.0), sample(math.ulp(0.0)))
    with pytest.raises(AssertionError):
        _assert_resources(sample(None), sample(0.0))


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime")
def test_captured_health_reaches_cli_and_webview(live):
    running = cli("start")
    port = read("settings.json")["port"]
    with channel(port) as connection:
        service = api.PlatformStub(connection)

        def sample():
            result = service.GetHealth(pb.Empty(), metadata=metadata(), timeout=3)
            return (
                result
                if all(
                    scope.HasField("utilization_percent")
                    for scope in (result.resources.machine, result.resources.job)
                )
                else None
            )

        captured = wait_until(sample)

    assert captured.launch == running["launch"] and not captured.provider_enabled
    for scope in (captured.resources.machine, captured.resources.job):
        assert 0 <= scope.utilization_percent <= 100
        assert 0 < scope.memory_used_bytes <= scope.memory_limit_bytes
        assert 0 <= time.time_ns() // 1_000_000 - scope.observed_at_unix_ms < 5000
    assert captured.resources.job.memory_limit_bytes == 4 * 1024**3
    if not captured.gpu_configured:
        assert not captured.resources.HasField("gpu")
    assert not captured.gpu_pid
    assert cli("stop")["state"] == "stopped"

    class Capture(api.PlatformServicer):
        def GetHealth(self, request, context):
            authenticate(context)
            return captured

    with take_lock("supervisor"), take_lock("backend"):
        server = serve(Capture(), api.add_PlatformServicer_to_server, port)
        try:
            write("state.json", dict(state="running", launch=captured.launch))
            snapshot = cli("status")["resources"]
            mounted = webview()
            _assert_resources(snapshot, mounted["resources"])
            assert mounted["launch"] == captured.launch
            assert int(mounted["desktop_received_at_unix_ms"]) >= int(
                snapshot["machine"]["observed_at_unix_ms"]
            )
            for name in ("job", "machine", "gpu"):
                if not captured.resources.HasField(name):
                    assert snapshot[name] is None
                    continue
                value = getattr(captured.resources, name)
                assert snapshot[name]["observed_at_unix_ms"] == str(value.observed_at_unix_ms)
                for field in ("memory_used_bytes", "memory_limit_bytes", "utilization_percent"):
                    expected = getattr(value, field) if value.HasField(field) else None
                    if isinstance(expected, int):
                        expected = str(expected)
                    assert snapshot[name][field] == expected
            # Exercise native precision and missing counters over the same TLS route.
            captured.resources.job.memory_used_bytes = 2**64 - 1
            captured.resources.machine.utilization_percent = 0.0
            captured.resources.job.ClearField("utilization_percent")
            boundary = cli("status")["resources"]
            _assert_resources(boundary, webview()["resources"])
            assert boundary["job"]["memory_used_bytes"] == str(2**64 - 1)
            assert boundary["machine"]["utilization_percent"] == 0
            assert boundary["job"]["utilization_percent"] is None
        finally:
            server.stop(0).wait()
            write("state.json", dict(state="stopped", launch=captured.launch))
