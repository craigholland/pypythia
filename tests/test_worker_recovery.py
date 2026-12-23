"""Drive budgets with a controlled clock, and exercise cancellation on real pipes."""

import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest
from provider_settings import declaration, settings

from backend.workers.recovery import Recovery


def test_window_excludes_loss_exactly_sixty_seconds_old():
    budget = Recovery()
    for now in [0, 5, 20, 60]:
        budget.lost(now)
        assert not budget.retry_at
        budget.ready()
    budget.lost(64.999)
    assert budget.remaining(64.999) == 60
    assert budget.remaining(124.998) == 1
    assert budget.remaining(124.999) == 0


def peer(mode="ok", path=None):
    command = [sys.executable, "-B", "-m", "tests.pipe_peer", mode]
    if path:
        command.append(str(path))
    return command


@pytest.fixture
def host(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    monkeypatch.setenv("PYPYTHIA_GPU_PYTHON", sys.executable)
    from backend.workers import processes
    from backend.workers.host import Host

    (tmp_path / "Logs").mkdir()
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: clock.now))
    engine = Host(
        "a" * 64,
        tmp_path,
        True,
        settings(
            tmp_path,
            declaration("extension", peer()),
            declaration("extension-gpu", peer(), gpu=True),
        ),
        4096,
    )
    engine.pool.commands.update(cpu=peer(), gpu=peer())
    engine.provider.attempts = 2
    engine.provider.next_retry = 1000
    try:
        yield engine, clock
    finally:
        engine.close()


def lose(engine, kind):
    worker = engine.pool.of_kind(kind)[0]
    worker.retiring = True
    engine.poll()
    assert worker.child.proc.poll() is not None
    return worker.pid


def complete(engine, kind):
    start, _ = engine.pool.starting[kind]
    replacement = start.result(timeout=5)
    engine.poll()
    assert replacement in engine.pool.of_kind(kind)
    return replacement.pid


def test_mixed_losses_and_failed_probe(host):
    engine, clock = host
    pool = engine.pool
    pool.add("cpu", "cpu", "extension")
    engine.set_gpu(True)
    for kind in ("cpu", "extension", "gpu", "extension-gpu", "cpu", "cpu"):
        previous = lose(engine, kind)
        assert complete(engine, kind) != previous
        assert not pool.inventory()[1]
    clock.now = 59
    lose(engine, "cpu")
    assert not pool.of_kind("cpu") and "cpu" not in pool.starting
    assert pool.inventory()[1] == [("cpu", "Four worker losses within 60 seconds", 60, False)]
    with pytest.raises(RuntimeError, match="cpu is unavailable"):
        pool.compute("cpu", str(uuid4()))
    for kind in ("extension", "gpu", "extension-gpu"):
        assert pool.compute(kind, str(uuid4()))[:2] == (1, 2)

    clock.now = 118.999
    engine.poll()
    assert not pool.starting
    clock.now = 119
    pool.commands["cpu"] = peer("version")
    engine.poll()
    with pytest.raises(ValueError, match="startup failed"):
        pool.starting["cpu"][0].result(timeout=5)
    engine.poll()
    assert not pool.starting
    assert pool.inventory()[1] == [("cpu", "Recovery attempt failed", 60, False)]
    clock.now = 178.999
    engine.poll()
    assert not pool.starting
    pool.commands["cpu"] = peer()
    clock.now = 179
    engine.poll()
    assert not pool.of_kind("cpu")
    complete(engine, "cpu")
    assert len(pool.of_kind("cpu")) == 1
    assert pool.inventory()[1] == [("cpu", "Starting replacement", 0, True)]
    complete(engine, "cpu")
    assert len(pool.of_kind("cpu")) == 2 and not pool.inventory()[1]
    assert engine.provider.attempts == 2


def test_failed_replacements_count_toward_only_their_own_limit(host):
    engine, _ = host
    pool = engine.pool
    pool.add("extension", "cpu")
    pool.commands["extension"] = peer("version")
    lose(engine, "extension")
    for attempt in range(3):
        with pytest.raises(ValueError, match="startup failed"):
            pool.starting["extension"][0].result(timeout=5)
        engine.poll()
        assert pool.compute("cpu", str(uuid4()))[:2] == (1, 2)
        engine.poll()
        assert ("extension" in pool.starting) == (attempt < 2)
    assert pool.inventory()[1] == [("extension", "Four worker losses within 60 seconds", 60, False)]
    assert engine.provider.attempts == 2


def test_release_discards_ready_but_unpublished_replacement(host):
    engine, _ = host
    engine.set_gpu(True)
    lose(engine, "gpu")
    ready = engine.pool.starting["gpu"][0].result(timeout=5)
    engine.set_gpu(False)
    engine.poll()
    assert ready.child.proc.poll() is not None
    assert engine.pool.inventory() == ({}, [])
    assert len(engine.pool.recovery["gpu"].losses) == 1


@pytest.mark.parametrize("failure", ["exchange", "start", "probe"])
def test_release_before_poll_preserves_failure(host, failure):
    engine, clock = host
    pool = engine.pool
    engine.set_gpu(True)
    for _ in range(2 if failure == "start" else 3):
        lose(engine, "gpu")
        complete(engine, "gpu")
    if failure == "exchange":
        pool.of_kind("gpu")[0].retiring = True
    else:
        pool.commands["gpu"] = peer("version")
        lose(engine, "gpu")
        if failure == "probe":
            clock.now = 60
            engine.poll()
        with pytest.raises(ValueError, match="startup failed"):
            pool.starting["gpu"][0].result(timeout=5)

    # The fourth loss or failed probe happened, but poll has not observed it.
    engine.set_gpu(False)
    pool.commands["gpu"] = peer()
    engine.set_gpu(True)
    engine.poll()
    assert not pool.of_kind("gpu") and not pool.starting
    assert pool.recovery["gpu"].remaining(clock.now) == 60
    assert pool.compute("extension-gpu", str(uuid4()))[:2] == (1, 2)
    clock.now += 60
    engine.poll()
    complete(engine, "gpu")
    assert not pool.inventory()[1]


def test_release_during_cooldown_cannot_restart_or_bypass_it(host):
    engine, clock = host
    engine.set_gpu(True)
    for _ in range(3):
        lose(engine, "extension-gpu")
        complete(engine, "extension-gpu")
    lose(engine, "extension-gpu")
    engine.set_gpu(False)
    assert engine.pool.inventory() == ({}, [])
    clock.now = 59
    engine.set_gpu(True)
    assert engine.pool.of_kind("gpu") and not engine.pool.of_kind("extension-gpu")
    engine.set_gpu(False)
    clock.now = 60
    engine.poll()
    assert not engine.pool.starting and not engine.pool.workers


@pytest.mark.parametrize("action", ["stop", "release"])
def test_cancel_unready_process(host, tmp_path, action):
    engine, _ = host
    engine.set_gpu(True)
    marker = tmp_path / "pending"
    engine.pool.commands["gpu"] = peer("stall-start", marker)
    lose(engine, "gpu")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (marker.exists() and marker.stat().st_size):
        time.sleep(0.01)
    process = psutil.Process(int(marker.read_text()))
    assert process.is_running()
    assert engine.pool.inventory()[0]["gpu"] == []
    start = time.monotonic()
    if action == "release":
        engine.set_gpu(False)
    else:
        engine.close()
    assert time.monotonic() - start < 5
    assert not process.is_running() and not engine.pool.starting and not engine.pool.workers
    assert len(engine.pool.recovery["gpu"].losses) == 1


def test_each_real_loss_survives_ordinary_inventory_and_release(host):
    engine, _ = host
    observed = []
    engine.pool.observe = lambda event, key: observed.append((event, key))
    engine.pool.add("cpu")
    for _ in range(2):
        lose(engine, "cpu")
        complete(engine, "cpu")
        engine.capacity()
        engine.poll()
    engine.pool.disable("cpu")
    assert observed == [("worker_lost", "cpu"), ("worker_recovered", "cpu")] * 2
