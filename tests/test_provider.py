"""Exercise provider negotiation and restart timing without sleeping."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from provider_settings import declaration, settings

from pythia_api.v1 import launch_pb2
from pythia_api.v1 import platform_pb2 as pb


@pytest.fixture
def provider(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    from backend.workers import processes as proc
    from backend.workers.launch import registry

    clock = SimpleNamespace(now=0.0, handshake=0.0)
    cap = pb.Capabilities(
        contract_major=1,
        features=["extension"],
        workers=[pb.WorkerRequirement(worker_type="extension", cpu_slots=1, memory_mib=512)],
    )
    config = settings(tmp_path, declaration("extension", [sys.executable, "-B"], memory=512))
    host = proc.Provider("a" * 64, registry(True, config, 4096))

    def negotiate(pipe, data):
        assert not host.active and host.ready_since is None
        clock.now += clock.handshake
        cap.instance = data.instance
        cap.launch = data.launch
        return cap

    def child(*args, **kwargs):
        process = SimpleNamespace(pid=123, poll=Mock(return_value=None), stdin=None)
        return SimpleNamespace(proc=process, terminate=Mock(), close_pipes=Mock())

    monkeypatch.setattr(proc, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(proc, "Child", child)
    monkeypatch.setattr(
        proc,
        "bootstrap",
        lambda dataset: launch_pb2.ProviderLaunch(
            instance="test", launch="launch", contract_major=1, submission_token="test-token"
        ),
    )
    monkeypatch.setattr(proc, "negotiate", negotiate)
    monkeypatch.setattr(proc, "event", Mock())
    return host, clock, cap


def disconnect(provider, clock):
    provider.proc.poll.return_value = 1
    provider.poll()
    assert provider.reason == "disconnected" and not provider.features
    clock.now += 0.5
    provider.poll()
    assert provider.proc is None
    clock.now += 0.5
    provider.poll()


def test_budget_returns_after_60_seconds_from_confirmed_readiness(provider):
    host, clock, _ = provider
    host.start()
    clock.handshake = 3
    disconnect(host, clock)
    clock.now += 59.5
    host.poll()
    assert host.attempts == 1
    clock.now += 0.5
    host.poll()
    assert host.attempts == 0
    for attempt in (1, 2, 3):
        disconnect(host, clock)
        assert host.reason == "ready" and host.attempts == attempt


@pytest.mark.parametrize("uptime", [0, 59.5])
def test_interrupted_windows_never_accumulate(provider, uptime):
    host, clock, _ = provider
    host.start()
    for attempt in (1, 2, 3):
        disconnect(host, clock)
        clock.now += uptime
        host.poll()
        assert host.attempts == attempt
    # A process first observed dead at the deadline cannot confirm readiness.
    clock.now += 0.5
    disconnect(host, clock)
    clock.now += 600
    host.poll()
    assert host.reason == "provider retries exhausted" and host.proc is None


def test_failed_negotiation_preserves_backoff(provider):
    host, clock, cap = provider
    host.start()
    cap.features.clear()
    disconnect(host, clock)
    for attempt, delay in enumerate((2, 4, 8), start=1):
        assert host.proc is None and "Incompatible" in host.reason
        clock.now += delay - 0.5
        host.poll()
        assert host.attempts == attempt and "Incompatible" in host.reason
        clock.now += 0.5
        host.poll()
    assert host.reason == "provider retries exhausted"


def test_initial_deployment_must_be_compatible(provider, monkeypatch):
    host, _, cap = provider
    cap.contract_major += 1
    with pytest.raises(ValueError, match="Incompatible"):
        host.start()
    host.launch = None
    with pytest.raises(ValueError, match="Provider required"):
        host.start()
    assert host.proc is None and not host.features and host.attempts == 0


@pytest.mark.parametrize("replay", [True, False])
def test_replaced_session_cannot_dispatch_or_receive_replay(
    provider, monkeypatch, tmp_path, replay
):
    from backend.domain.diagnostic import Diagnostic
    from backend.research_engine import engine

    host, _, _ = provider
    host.start()
    original = host.active
    from backend.domain.diagnostic import Caller, Receipt, Stored
    from backend.domain.errors import Draining
    from backend.workers.host import Host

    storage = Mock()
    workers = Host(host.dataset, tmp_path / "file", False, None, 4096)
    workers.provider = host
    workers.pool.compute = Mock(side_effect=AssertionError("Unexpected dispatch"))
    service = engine.Engine(host.dataset, storage, workers)
    task = Diagnostic("39e2fd99-bc64-4713-a1ee-e22cc75df265", host.dataset, "extension", b"ref")

    def wait_for_ledger(key):
        host.close()
        host.start()
        assert host.active is not original
        return Stored(task, Receipt(1, 2, 3), Caller("provider", "sample-lab")) if replay else None

    storage.lookup.side_effect = wait_for_ledger
    with pytest.raises(Draining):
        service.submit(task, original.grant)
    workers.pool.compute.assert_not_called()
    storage.commit.assert_not_called()
    workers.close()


def test_failed_windows_relaunch_consumes_only_provider_budget(provider, monkeypatch):
    from backend.workers import processes as proc

    host, clock, _ = provider
    host.start()
    monkeypatch.setattr(proc, "Child", Mock(side_effect=proc.psutil.NoSuchProcess(123)))
    disconnect(host, clock)
    assert host.attempts == 1 and host.ready_since is None and host.active is None
    assert host.next_retry == clock.now + 2


def test_provider_observations_follow_transitions_only(provider):
    host, clock, _ = provider
    observed = []
    host.observe = lambda event, worker: observed.append((event, worker))
    host.start()
    host.poll()
    for _ in range(4):
        disconnect(host, clock)
    host.poll()
    assert observed == [("provider_ready", ""), ("provider_lost", "")] * 4 + [
        ("provider_unavailable", "")
    ]
