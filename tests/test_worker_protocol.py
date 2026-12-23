"""Compatibility and fault injection on real Windows pipes without live services."""

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from uuid import uuid4

import psutil
import pytest
from provider_settings import declaration, settings

from backend.domain.diagnostic import Diagnostic
from backend.workers.protocol import MAJOR, MAX_BYTES, receive, send
from pythia_api.v1 import worker_pb2 as pb


def test_v1_wire_contract():
    # Independent of the current generator. Freeze field numbers, types and oneofs.
    assert MAJOR == 1 and pb.DESCRIPTOR.package == "pythia.worker.v1"
    assert pb.Result(checksum=0).HasField("checksum")
    expected = {
        "Identity": "major:13 instance:9 exchange:9 worker_type:9 dataset:9",
        "Initialize": "read_path:9",
        "Ready": "capabilities:9*",
        "Diagnostic": "submission_id:9 input_ref:12",
        "Result": "submission_id:9 row_count:4 checksum:4",
        "Command": "identity:Identity initialize:Initialize diagnostic:Diagnostic heartbeat:Heartbeat shutdown:Shutdown",
        "Reply": "identity:Identity pid:13 ready:Ready result:Result heartbeat:Heartbeat shutdown:Shutdown",
    }
    for name, layout in expected.items():
        descriptor = pb.DESCRIPTOR.message_types_by_name[name]
        for number, item in enumerate(layout.split(), 1):
            field = descriptor.fields_by_number[number]
            field_type = field.message_type.name if field.message_type else str(field.type)
            assert f"{field.name}:{field_type}" + ("*" if field.is_repeated else "") == item
    for message, group, names in (
        (pb.Command, "operation", "initialize diagnostic heartbeat shutdown"),
        (pb.Reply, "outcome", "ready result heartbeat shutdown"),
    ):
        assert {f.name for f in message.DESCRIPTOR.oneofs_by_name[group].fields} >= set(
            names.split()
        )
    stream = BytesIO()
    send(stream, pb.Command(heartbeat=pb.Heartbeat()))
    assert stream.getvalue() == bytes.fromhex("02000000 2200")


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\x01",
        b"\0" * 4,
        (MAX_BYTES + 1).to_bytes(4, "little"),
        bytes.fromhex("02000000 22"),
        bytes.fromhex("01000000 ff"),
    ],
)
def test_bad_frames(bad):
    with pytest.raises(RuntimeError):
        receive(BytesIO(bad), pb.Reply())


@pytest.fixture
def pool(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    (tmp_path / "Logs").mkdir()
    from backend.workers.launch import registry
    from backend.workers.processes import Pool

    config = settings(tmp_path, declaration("extension", [sys.executable, "-B"]))
    pool = Pool("a" * 64, tmp_path / "fixture", registry(True, config, 4096))
    try:
        yield pool
    finally:
        pool.close()


def start(pool, mode, extra=None):
    pool.commands["extension"] = [
        sys.executable,
        "-B",
        "-m",
        "tests.pipe_peer",
        mode,
        extra or str(os.getpid()),
    ]
    pool.add("extension")
    return pool.workers[-1]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"cpu": [sys.executable]},
        {"extension": "worker.exe"},
        {"extension": ["relative.exe"]},
        {"extension": [sys.executable, 0]},
        {"extension": [sys.executable], "other": ["other.exe"]},
    ],
)
def test_only_registered_commands(pool, bad):
    from backend.workers.launch import registry

    with pytest.raises(ValueError):
        registry(True, bad, 4096)
    assert "extension" not in registry(False, bad, 4096).types
    with pytest.raises(ValueError, match="Unregistered"):
        pool.add("unregistered")
    with pytest.raises(ValueError, match="Unknown executor"):
        Diagnostic(str(uuid4()), pool.version, sys.executable).validate()


@pytest.mark.parametrize("mode", ["type", "version", "pid", "capability", "legacy"])
def test_bad_handshake(pool, mode):
    with pytest.raises(ValueError, match="startup failed"):
        start(pool, mode)
    assert not pool.workers


@pytest.mark.parametrize(
    "mode", ["wrong-key", "wrong-pid", "late", "dataset", "no-checksum", "oversize"]
)
def test_bad_result_retires_pipe(pool, mode):
    worker = start(pool, mode)
    key = str(uuid4())
    if mode == "late":
        assert pool.compute("extension", key) == (1, 2, worker.pid)
    with pytest.raises(RuntimeError, match="interrupted"):
        pool.compute("extension", key)
    assert worker.retiring
    with pytest.raises(RuntimeError, match="unavailable"):
        pool.compute("extension", key)


def test_missing_heartbeat_replaces_entire_tree(pool, monkeypatch):
    from backend.workers import channel

    monkeypatch.setattr(channel, "HEARTBEAT", 0.25)
    worker = start(pool, "silent")
    processes = [psutil.Process(pid) for pid in {worker.pid, worker.child.proc.pid}]
    worker.next_ping = 0
    pool.commands["extension"][-2:] = ["previous-instance", worker.instance]
    pool.reconcile()
    assert not psutil.wait_procs(processes, timeout=3)[1]
    assert worker.child.proc.stdout.closed and worker.child.proc.stdin.closed
    pool.starting["extension"][0].result(timeout=5)
    pool.reconcile()
    (replacement,) = pool.workers
    assert worker.instance != replacement.instance
    with pytest.raises(RuntimeError, match="interrupted"):
        replacement.check(str(uuid4()))


@pytest.mark.parametrize("mode", ["silent", "pulses"])
def test_bounded_assignment(pool, mode, monkeypatch):
    from backend.workers import channel

    monkeypatch.setattr(channel, "HEARTBEAT", 0.2)
    monkeypatch.setattr(channel, "DIAGNOSTIC", 0.45)
    worker = start(pool, mode)
    with pytest.raises(RuntimeError) as failure:
        worker.check(str(uuid4()))
    assert isinstance(failure.value.__cause__, TimeoutError)
    assert worker.retiring


def test_busy_and_shutdown(pool, monkeypatch):
    from backend.workers import channel

    monkeypatch.setattr(channel, "HEARTBEAT", 0.3)
    worker = start(pool, "slow")
    with ThreadPoolExecutor(1) as thread:
        run = thread.submit(worker.check, str(uuid4()))
        until = time.monotonic() + 2
        while worker.available and time.monotonic() < until:
            time.sleep(0.005)
        with pytest.raises(RuntimeError, match="busy"):
            worker.check(str(uuid4()))
        assert worker.healthy()
        with pytest.raises(RuntimeError, match="unavailable"):
            pool.compute("extension", str(uuid4()))
        assert run.result() == (1, 2, worker.pid)
    assert worker.available
    pool.close()
    assert worker.retiring and worker.child.proc.returncode == 0
    assert worker.child.proc.stdout.closed and worker.child.proc.stdin.closed


@pytest.mark.parametrize("mode", ["ok", "wrong-key"])
def test_removal_drains_only_the_current_exchange(pool, monkeypatch, mode):
    worker = start(pool, mode)
    entered, release, removed = threading.Event(), threading.Event(), threading.Event()
    exchange, close = worker._exchange, worker.close
    outcomes = []

    def pause(command, expected, timeout):
        outcomes.append(expected)
        if expected == "result":
            entered.set()
            assert release.wait(4)
        return exchange(command, expected, timeout)

    def drain():
        removed.set()
        close()

    monkeypatch.setattr(worker, "_exchange", pause)
    monkeypatch.setattr(worker, "close", drain)
    with ThreadPoolExecutor(2) as threads:
        active = threads.submit(pool.compute, "extension", str(uuid4()))
        assert entered.wait(3)
        retiring = threads.submit(pool.close)
        try:
            assert removed.wait(3)
            assert not pool.of_kind("extension") and not retiring.done()
            with pytest.raises(RuntimeError, match="unavailable"):
                pool.compute("extension", str(uuid4()))
        finally:
            release.set()
        if mode == "ok":
            assert active.result(timeout=3) == (1, 2, worker.pid)
        else:
            with pytest.raises(RuntimeError, match="interrupted"):
                active.result(timeout=3)
        retiring.result(timeout=4)
    assert outcomes == (["result", "shutdown"] if mode == "ok" else ["result"])
    assert worker.child.proc.stdout.closed and worker.child.proc.stdin.closed
    with pytest.raises(RuntimeError, match="retiring"):
        worker.check(str(uuid4()))


def test_process_poll_keeps_idle_pipe_available(pool, monkeypatch):
    worker = start(pool, "ok")
    observed, resume = threading.Event(), threading.Event()
    poll = worker.child.proc.poll

    def observe():
        if not observed.is_set():
            observed.set()
            assert resume.wait(5)
        return poll()

    monkeypatch.setattr(worker.child.proc, "poll", observe)
    with ThreadPoolExecutor(1) as thread:
        observation = thread.submit(worker.healthy)
        try:
            assert observed.wait(3)
            assert pool.inventory()[1] == []
            assert pool.compute("extension", str(uuid4())) == (1, 2, worker.pid)
        finally:
            resume.set()
        assert observation.result(timeout=3)
