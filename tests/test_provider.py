"""Exercise provider negotiation and restart timing without sleeping."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def provider(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    monkeypatch.setenv("PYPYTHIA_PROVIDER_ROOT", str(tmp_path))
    monkeypatch.setenv("PYPYTHIA_PROVIDER_PYTHON", sys.executable)
    from backend.workers import processes as proc

    clock = SimpleNamespace(now=0.0, handshake=0.0)
    cap = proc.pb.Capabilities(contract_major=proc.MAJOR, features=["extension"])

    def launch(*args, env, **kwargs):
        cap.instance = env["PYPYTHIA_INSTANCE"]
        return SimpleNamespace(pid=123, poll=Mock(return_value=None))

    def negotiate(*args, **kwargs):
        clock.now += clock.handshake
        return cap

    monkeypatch.setattr(proc, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(proc, "sp", SimpleNamespace(Popen=launch, DEVNULL=-1))
    monkeypatch.setattr(proc, "read", lambda name: {"extport": 0})
    monkeypatch.setattr(proc, "channel", nullcontext)
    monkeypatch.setattr(proc, "metadata", lambda name: ())
    monkeypatch.setattr(
        proc.api, "ProviderStub", lambda conn: SimpleNamespace(GetCapabilities=negotiate)
    )
    monkeypatch.setattr(proc, "event", Mock())
    monkeypatch.setattr(proc, "end", Mock())
    return proc.Provider(), clock, cap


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
    monkeypatch.delenv("PYPYTHIA_PROVIDER_ROOT")
    with pytest.raises(ValueError, match="Provider required"):
        host.start()
    assert host.proc is None and not host.features and host.attempts == 0
