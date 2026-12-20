"""Explicit opt-in. Runs against a freshly initialized, isolated runtime only."""

import json
import os
import subprocess as sp
import sys
import time
import uuid
from pathlib import Path

import grpc
import psutil
import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)
BIN = Path("target/debug/pythia.exe").resolve()


def cli(*args):
    return json.loads(sp.check_output([BIN, *args], timeout=55))


def wait_until(fn, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = fn()
            if result:
                return result
        except sp.CalledProcessError:
            pass
        time.sleep(0.12)
    raise AssertionError("Timed out waiting for runtime state")


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    base = tmp_path_factory.mktemp("pythia") / "runtime"
    with pytest.MonkeyPatch.context() as env:
        env.setenv("PYPYTHIA_HOME", str(base))
        env.setenv("ENABLE_PYTHIA_CORE", "false")
        env.setenv("CUPY_CACHE_DIR", str(base / "cupy"))
        env.setenv("WEBVIEW2_USER_DATA_FOLDER", str(base / "webview"))
        cmd = [sys.executable, "-m", "backend.database"]
        try:
            sp.run([*cmd, "init"], check=True)
            assert cli("status")["state"] == "new"
            yield base
        finally:
            if (base / "state.json").exists() and json.loads((base / "state.json").read_text())[
                "state"
            ] in ("running", "starting", "recovering"):
                cli("stop")
            if (base / "data/postmaster.pid").exists():
                sp.run([*cmd, "stop"], check=True)


def webview():
    env = os.environ | {"PYPYTHIA_SMOKE": "1"}
    output = sp.check_output([BIN.with_name("pythia-desktop.exe")], env=env, timeout=60, text=True)
    return json.loads(next(line[8:] for line in output.splitlines() if line.startswith("WEBVIEW ")))


def test_shared_clients(live):
    with sp.Popen([BIN, "start"], stdout=sp.PIPE) as p:
        snapshot = webview()
        result = json.loads(p.communicate(timeout=50)[0])
    assert result["backend_pid"] == snapshot["backend_pid"] == cli("status")["backend_pid"]
    assert result["database_ready"] and not result["provider_enabled"]
    assert result["cpu_pids"]
    from backend.rpc import channel
    from backend.runtime import read
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    with channel(read("settings.json")["port"]) as conn, pytest.raises(grpc.RpcError) as error:
        api.PlatformStub(conn).GetHealth(pb.Empty(), timeout=3)
    assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_lost_reply(live):
    cli("start")
    lost_reply(live)


def lost_reply(home):
    from backend.rpc import channel, metadata
    from backend.runtime import connection, read
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    label = uuid.uuid4().hex
    with connection() as db:
        with db.transaction():
            # Block only the insert. Kill our own client after the service received its RPC.
            db.execute("LOCK TABLE diagnostics IN SHARE MODE")
            with sp.Popen([BIN, "diagnose", label], stdout=sp.PIPE) as client:
                try:
                    wait_until(
                        lambda: db.execute(
                            "SELECT 1 FROM pg_locks WHERE relation='diagnostics'::regclass AND NOT granted"
                        ).fetchone(),
                        8,
                    )
                    saved = json.loads((home / "requests" / f"request-{label}.json").read_text())
                    assert client.poll() is None
                finally:
                    client.kill()
        key = saved["submission_id"]
        query = "SELECT worker_pid FROM diagnostics WHERE submission_id=%s"
        original = wait_until(lambda: db.execute(query, (key,)).fetchone())
        result = cli("diagnose", label)
        assert result == dict(
            submission_id=key, worker_pid=original[0], row_count=65536, checksum=2147450880
        )
        assert len(db.execute(query, (key,)).fetchall()) == 1
        with (
            channel(read("settings.json")["port"]) as conn,
            pytest.raises(grpc.RpcError) as rejected,
        ):
            api.PlatformStub(conn).SubmitDiagnostic(
                pb.Submission(**(saved | {"executor": "gpu"})), metadata=metadata(), timeout=3
            )
        assert rejected.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_recovery(live):
    original = cli("start")
    supervisor = original["supervisor_pid"]

    def interrupt(pid):
        proc = psutil.Process(pid)
        assert supervisor in [p.pid for p in proc.parents()]
        assert proc.name().lower().startswith("python")
        proc.kill()
        proc.wait(5)

    def replacement(field, old):
        def probe():
            current = cli("status")
            if current["state"] == "running" and current[field] != old:
                return current
            return None

        return wait_until(probe)

    interrupt(original["cpu_pids"][0])
    second = replacement("cpu_pids", original["cpu_pids"])
    assert second["backend_pid"] == original["backend_pid"]
    interrupt(second["backend_pid"])
    third = replacement("backend_pid", second["backend_pid"])
    assert third["supervisor_pid"] == supervisor
    assert not psutil.pid_exists(second["cpu_pids"][0])
    assert cli("restart")["backend_pid"] != third["backend_pid"]
    assert cli("stop")["state"] == "stopped"
    assert webview()["state"] == "stopped"
    assert cli("status")["state"] == "stopped"


def test_gpu(live):
    if os.getenv("PYPYTHIA_TEST_GPU") != "1":
        pytest.skip("optional GPU")
    cpu = cli("start")
    enabled = cli("gpu-on")
    try:
        gpu = cli("diagnose", "accelerator", "gpu")
        assert gpu["worker_pid"] == enabled["gpu_pid"]
        assert gpu["checksum"] == cli("diagnose", "control")["checksum"]
    finally:
        after = cli("gpu-off")
    assert after["cpu_pids"] == cpu["cpu_pids"] and not psutil.pid_exists(enabled["gpu_pid"])


def test_database_loss_and_retry(live):
    running = cli("start")
    db = [sys.executable, "-m", "backend.database"]
    sp.run([*db, "stop"], check=True, timeout=30)
    try:
        assert not cli("status")["database_ready"]
        result = sp.run([BIN, "diagnose", "outage"], capture_output=True, text=True, timeout=10)
        assert result.returncode and "Database unavailable" in result.stderr
        request = json.loads((live / "requests/request-outage.json").read_text())
    finally:
        sp.run([*db, "start"], check=True, timeout=30)
    assert cli("status")["backend_pid"] == running["backend_pid"]
    assert cli("diagnose", "outage")["submission_id"] == request["submission_id"]


def test_failed_start_requires_reset(live):
    cli("start")
    cli("stop")
    path = live / "settings.json"
    original = path.read_text()
    try:
        path.write_text(json.dumps(json.loads(original) | {"workers": 0}))
        failed = sp.run([BIN, "start"], text=True, capture_output=True, timeout=30)
        assert failed.returncode and "one to four CPU workers" in failed.stderr
    finally:
        path.write_text(original)
    assert cli("status")["state"] == "failed"
    assert sp.run([BIN, "start"], capture_output=True, timeout=10).returncode
    assert cli("reset")["state"] == "stopped"
    assert cli("start")["state"] == "running"
