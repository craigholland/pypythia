"""Exercise the real 60-second cooldown with an isolated synthetic provider."""

import os
import time
from uuid import uuid4

import grpc
import psutil
import pytest
from test_live import cleanup, cli, wait_until
from test_live_storage import DB, manage
from test_live_workers import configure

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime")
def test_isolated_recovery(tmp_path, monkeypatch):
    runtime, cluster = tmp_path / "runtime", tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    from backend.adapters.rpc import channel, metadata
    from backend.adapters.runtime import read

    try:
        manage("init", "--postgresql", cluster, "--datasets", tmp_path / "data")
        _, _, proof = configure(runtime, tmp_path, monkeypatch)
        start = cli("start")
        with channel(read("settings.json")["port"]) as conn:
            stub = api.PlatformStub(conn)
            headers = metadata() + (("x-pythia-launch", start["launch"]),)
            exercise(stub, headers, start, proof)
        assert not (runtime / "State/rejection.json").exists()
        assert not read("state.json")["failures"]
    finally:
        cleanup(runtime, DB, cluster)


def exercise(stub, headers, start, proof):
    backend = psutil.Process(start["backend_pid"])

    def health():
        h = stub.GetHealth(pb.Empty(), metadata=headers, timeout=1)
        assert h.backend_pid == backend.pid and h.launch == start["launch"]
        assert h.provider_ready and h.supervisor_pid == start["supervisor_pid"]
        return h

    def diagnostic(kind):
        request = pb.Submission(submission_id=str(uuid4()), dataset=start["dataset"], executor=kind)
        return stub.SubmitDiagnostic(request, metadata=headers, timeout=3)

    def provider():
        h = health()
        assert not h.worker_recovery and list(h.features) == ["diagnostic"]
        return next(w for w in h.worker_catalog.types if w.requirements.worker_type == "quartz")

    def ready():
        return not provider().HasField("recovery")

    def terminate(pid):
        worker = psutil.Process(pid)
        assert worker in backend.children(recursive=True)
        proof.unlink()
        worker.kill()
        worker.wait(4)

    original = cli("diagnose", "original", "quartz")
    start_pid = pid = original["worker_pid"]
    # Hold a real replacement before its ready frame. Exercise both RPC paths.
    hold = proof.with_suffix(".hold")
    hold.touch()
    try:
        terminate(pid)
        wait_until(proof.with_suffix(".waiting").exists, seconds=8)
        issue = provider()
        assert issue.HasField("recovery") and not issue.available
        assert diagnostic("cpu").worker_pid in start["cpu_pids"]
    finally:
        hold.unlink()

    for _ in range(3):
        wait_until(lambda: proof.exists() and ready(), seconds=8)
        previous, pid = pid, diagnostic("quartz").worker_pid
        assert pid != previous
        lost_at = time.monotonic()
        terminate(pid)

    def cooling():
        return provider().recovery.retry_after_seconds

    wait_until(cooling, seconds=5)
    entry = next(
        w
        for w in cli("status")["worker_catalog"]["types"]
        if w["requirements"]["worker_type"] == "quartz"
    )
    assert not entry["available"]
    issue = entry["recovery"]
    assert "Four worker losses" in issue["reason"] and 0 < issue["retry_after_seconds"] <= 60
    with pytest.raises(grpc.RpcError) as failure:
        diagnostic("quartz")
    assert failure.value.code() == grpc.StatusCode.UNAVAILABLE
    assert "quartz" in failure.value.details() and "Retry in" in failure.value.details()
    assert diagnostic("cpu").checksum == 2147450880
    assert cli("receipt", "original") == original
    assert cli("diagnose", "original", "quartz")["worker_pid"] == start_pid

    # Real elapsed time, with no test-only override in the running backend.
    time.sleep(max(0, lost_at + 58 - time.monotonic()))
    assert cooling() and not proof.exists()
    wait_until(ready, seconds=12)
    assert time.monotonic() - lost_at >= 60
    recovered = diagnostic("quartz")
    assert recovered.worker_pid != pid and recovered.checksum == 2147450897
    assert health().backend_pid == backend.pid
