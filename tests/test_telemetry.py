"""Controlled observations without workers, a database or a device."""

import os
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from backend.adapters import counters, telemetry
from backend.api.platform import Platform
from backend.domain.telemetry import Sample
from backend.research_engine.engine import Engine
from backend.workers.host import Host
from pythia_api.v1 import platform_pb2 as pb

LAUNCH = "a" * 32
ZERO = Sample(1234, 0.0, 0, 2**53 + 1)


def test_busy_deltas_have_no_fake_first_interval_or_counter_reset():
    usage = counters._Usage()
    assert usage.percent(5, 10) is None
    assert usage.percent(5, 20) == 0
    assert usage.percent(8, 30) == 30
    assert usage.percent(1, 50) is None
    assert usage.percent(1, 50) is None
    assert usage.percent(12, 60) == 100


def test_unsupported_job_counter_keeps_the_verified_hard_limit(monkeypatch):
    job = Mock()
    job.__int__ = Mock(return_value=1)
    monkeypatch.setattr(counters.win32job, "OpenJobObject", lambda *_: job)
    monkeypatch.setattr(
        counters.win32job,
        "QueryInformationJobObject",
        lambda *_: {"TotalUserTime": 0, "TotalKernelTime": 0},
    )
    monkeypatch.setattr(counters, "_query_job", lambda *_: 0)
    monkeypatch.setattr(counters.ct, "get_last_error", lambda: 50)
    value = counters.job_counter(2**34)()
    assert value.memory_used_bytes is None
    assert value.memory_limit_bytes == 2**34
    job.Close.assert_called_once()


def test_health_does_not_wait_for_sampling_or_dispatch_work(monkeypatch):
    monkeypatch.setenv("PYPYTHIA_LAUNCH", LAUNCH)
    monkeypatch.setenv("PYPYTHIA_SUPERVISOR", str(os.getpid()))
    monkeypatch.delenv("PYPYTHIA_GPU_PYTHON", raising=False)
    host = Host("b" * 64, Path("fixture"), False, None, 4096)
    host.compute = Mock(side_effect=AssertionError("unexpected work"))
    engine = Engine(host.pool.version, Mock(ready=lambda: True), host)
    entered, unblock, finished = Event(), Event(), Event()

    def blocked():
        entered.set()
        unblock.wait(10)
        finished.set()
        return ZERO

    monkeypatch.setattr(telemetry, "machine_counter", lambda: lambda: ZERO)
    monkeypatch.setattr(telemetry, "job_counter", lambda _: blocked)
    gpu = Mock()
    monkeypatch.setattr(telemetry, "gpu_counter", gpu)
    try:
        with telemetry.monitor(LAUNCH, 4096, False) as read:
            assert entered.wait(4)
            service = Platform(engine, resources=read)
            reply = pb.Health.FromString(service.health().SerializeToString())
            assert not reply.provider_enabled
            assert not reply.HasField("event_feed")
            assert not reply.resources.HasField("gpu")
            assert not reply.resources.HasField("job")
            assert not finished.is_set()
            monkeypatch.setenv("PYPYTHIA_LAUNCH", "c" * 32)
            assert not service.health().resources.ListFields()
        assert not finished.is_set()
        host.compute.assert_not_called()
        gpu.assert_not_called()
    finally:
        unblock.set()
        host.close()
    assert finished.wait(4)
    assert read().job is None


def test_transient_failure_keeps_old_timestamp_then_recovers(monkeypatch):
    retry, resume, following = Event(), Event(), Event()
    recovered = Sample(2345, 3.5, 42, 100)

    def readings():
        yield ZERO
        yield OSError("device lost")
        retry.set()
        resume.wait(6)
        yield recovered
        following.set()
        while True:
            yield recovered

    monkeypatch.setattr(telemetry, "machine_counter", lambda: lambda: ZERO)
    monkeypatch.setattr(telemetry, "job_counter", lambda _: lambda: ZERO)
    monkeypatch.setattr(telemetry, "gpu_counter", Mock(side_effect=readings()))
    with telemetry.monitor(LAUNCH, 4096, True) as read:
        try:
            assert retry.wait(6)
            assert read().gpu == ZERO
            assert read().machine == ZERO
        finally:
            resume.set()
        assert following.wait(6)
        assert read().gpu == recovered


@pytest.mark.parametrize("mask", ["", "1", "1,0", "GPU-other"])
def test_unknown_device_binding_never_reports_the_first_device(monkeypatch, mask):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", mask)
    monkeypatch.setattr(counters, "_driver", Mock(side_effect=AssertionError))
    assert counters.gpu_counter() is None


def test_device_partial_support_and_transient_errors(monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    driver = Mock()
    monkeypatch.setattr(counters, "_driver", lambda: driver)
    driver.nvmlInit_v2.return_value = 0
    driver.nvmlDeviceGetHandleByIndex_v2.return_value = 0
    driver.nvmlDeviceGetUtilizationRates.return_value = 3

    def count(out):
        out._obj.value = 1
        return 0

    def memory(_, out):
        out._obj.total = 2**34
        out._obj.free = 2**34 - 4096
        out._obj.reserved = 4096
        return 0

    driver.nvmlDeviceGetCount_v2.side_effect = count
    driver.nvmlDeviceGetMemoryInfo_v2.side_effect = memory
    value = counters.gpu_counter()
    assert value.utilization_percent is None
    assert (value.memory_used_bytes, value.memory_limit_bytes) == (0, 2**34)
    driver.nvmlDeviceGetUtilizationRates.return_value = 999
    with pytest.raises(OSError):
        counters.gpu_counter()
    driver.nvmlDeviceGetCount_v2.side_effect = None
    driver.nvmlDeviceGetCount_v2.return_value = 0
    assert counters.gpu_counter() is None
    assert driver.nvmlShutdown.call_count == 3
