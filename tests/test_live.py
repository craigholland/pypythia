"""Explicit opt-in. Runs against a freshly initialized, isolated runtime only."""

import json
import os
import sqlite3
import subprocess as sp
import sys
import time
import uuid
from contextlib import closing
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


def cleanup(home, db, database=None):
    from backend.adapters.paths import runtime_root

    if runtime_root() != home.resolve():
        raise RuntimeError("Refusing cleanup outside the test runtime")
    database = database or home.parent / "PostgreSQL"
    errors = []
    try:
        path = home / "State/state.json"
        if path.exists() and json.loads(path.read_text())["state"] in (
            "running",
            "starting",
            "recovering",
        ):
            cli("stop")
    except Exception as exc:
        exc.add_note(f"Backend cleanup failed in {home}")
        errors.append(exc)
        # If the state file or CLI failed, drain only this test's last ready launch.
        try:
            ready = home / "State/ready.json"
            if ready.exists():
                intent = {"launch": json.loads(ready.read_text())["launch"], "action": "stop"}
                temp = home / "State/cleanup.tmp"
                temp.write_text(json.dumps(intent))
                temp.replace(home / "State/intent.json")
                wait_until(
                    lambda: all(
                        idle(home / "State" / f"{name}.lock") for name in ("supervisor", "backend")
                    )
                )
        except Exception as fallback:
            fallback.add_note(f"Fallback drain failed in {home}")
            errors.append(fallback)
    finally:
        if (database / "Data/postmaster.pid").exists():
            try:
                sp.run([*db, "stop"], check=True, timeout=30)
            except Exception as exc:
                exc.add_note(f"PostgreSQL cleanup failed in {home}")
                errors.append(exc)
    if errors:
        raise ExceptionGroup("Test runtime cleanup failed", errors)


def idle(path):
    try:
        with path.open("rb") as f:
            f.read(1)
    except FileNotFoundError:
        return True
    except PermissionError:
        return False
    return True


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    base = tmp_path_factory.mktemp("pythia") / "home"
    with pytest.MonkeyPatch.context() as env:
        env.delenv("PYPYTHIA_RUNTIME", raising=False)
        env.setenv("PYPYTHIA_HOME", str(base))
        env.setenv("ENABLE_PYTHIA_CORE", "false")
        env.setenv("CUPY_CACHE_DIR", str(base / "cupy"))
        env.setenv("WEBVIEW2_USER_DATA_FOLDER", str(base / "webview"))
        cmd = [sys.executable, "-m", "backend.database"]
        try:
            sp.run([*cmd, "init"], check=True)
            assert cli("status")["state"] == "new"
            yield base / "Runtime"
        finally:
            cleanup(base / "Runtime", cmd)


def webview():
    env = os.environ | {"PYPYTHIA_SMOKE": "1"}
    output = sp.check_output([BIN.with_name("pythia-desktop.exe")], env=env, timeout=60, text=True)
    return json.loads(next(line[8:] for line in output.splitlines() if line.startswith("WEBVIEW ")))


def test_shared_clients(live):
    with sp.Popen([BIN, "start"], stdout=sp.PIPE) as p:
        snapshot = webview()
        result = json.loads(p.communicate(timeout=50)[0])
    # The desktop can join a launch while the CLI is still starting it.
    if snapshot["state"] == "starting":
        snapshot = webview()
    assert result["backend_pid"] == snapshot["backend_pid"] == cli("status")["backend_pid"]
    assert result["database_ready"] and not result["provider_enabled"]
    assert result["cpu_pids"]
    from backend.adapters.rpc import channel
    from backend.adapters.runtime import read
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    with channel(read("settings.json")["port"]) as conn, pytest.raises(grpc.RpcError) as error:
        api.PlatformStub(conn).GetHealth(pb.Empty(), timeout=3)
    assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_reconnected_mutations_require_current_launch(live):
    from backend.adapters.rpc import channel, metadata
    from backend.adapters.runtime import connection, read
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    original = cli("start")
    key = str(uuid.uuid4())
    previous = metadata() + (("x-pythia-launch", original["launch"]),)
    replacement = cli("restart")
    assert replacement["launch"] != original["launch"]
    with channel(read("settings.json")["port"]) as conn:
        stub = api.PlatformStub(conn)
        for method, request in [
            (stub.SetGpu, pb.GpuRequest(enabled=True)),
            (
                stub.SubmitDiagnostic,
                pb.Submission(submission_id=key, dataset=original["dataset"], executor="cpu"),
            ),
        ]:
            with pytest.raises(grpc.RpcError) as denied:
                method(request, metadata=previous, timeout=3)
            assert denied.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    with connection() as db:
        assert (
            db.execute("SELECT 1 FROM diagnostics WHERE submission_id=%s", (key,)).fetchone()
            is None
        )
    assert not cli("status")["gpu_pid"]


def lose_reply(home):
    from backend.adapters.maintenance import administrator

    label = uuid.uuid4().hex
    with administrator() as db:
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
                    saved = json.loads((home / "Requests" / f"request-{label}.json").read_text())
                    assert client.poll() is None
                finally:
                    client.kill()
        key = saved["submission_id"]
        query = "SELECT worker_pid FROM diagnostics WHERE submission_id=%s"
        original = wait_until(lambda: db.execute(query, (key,)).fetchone())
    return label, saved, original[0]


def test_lost_reply(live):
    from backend.adapters.runtime import connection

    cli("start")
    label, saved, worker_pid = lose_reply(live)
    with connection() as db:
        key = saved["submission_id"]
        recovered = cli("receipt", label)
        result = cli("diagnose", label)
        assert recovered == result
        assert result == dict(
            submission_id=key, worker_pid=worker_pid, row_count=65536, checksum=2147450880
        )
        assert db.execute(
            "SELECT count(*) FROM diagnostics WHERE submission_id=%s", (key,)
        ).fetchone() == (1,)


def wait_for_cpu_replacement(original, lost_pid):
    # Health remains available between removal and replacement readiness.
    def probe():
        current = cli("status")
        pids = current["cpu_pids"]
        if (
            current["state"] == "running"
            and len(pids) == len(original["cpu_pids"])
            and lost_pid not in pids
            and set(pids).difference(original["cpu_pids"])
        ):
            return current

    fresh = wait_until(probe)
    assert fresh["backend_pid"] == original["backend_pid"]
    return fresh


def journal_rows(live):
    with closing(sqlite3.connect(live / "State/events.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY sequence")]


def verify_confirmation(live, status):
    item = status["transition"].copy()
    assert isinstance(item["occurred_at_unix_ms"], str)
    item["occurred_at_unix_ms"] = int(item["occurred_at_unix_ms"])
    assert item == json.loads((live / "State/state.json").read_text())["transition"]
    assert item["kind"] == "backend_" + status["state"]
    assert len(item["event_id"]) == 32 and item["occurred_at_unix_ms"] > 0
    wait_until(lambda: any(row["event_id"] == item["event_id"] for row in journal_rows(live)))
    (match,) = [row for row in journal_rows(live) if row["event_id"] == item["event_id"]]
    assert {key: match[key] for key in item} == item


def test_recovery(live):
    original = cli("start")
    supervisor = original["supervisor_pid"]
    owner = psutil.Process(supervisor)
    # Keep process identities while the tree is intact. An orphaned console
    # host is no longer discoverable through the supervisor after shutdown.
    owned = owner.children(recursive=True)

    def interrupt(pid):
        proc = psutil.Process(pid)
        assert supervisor in [p.pid for p in proc.parents()]
        assert proc.name().lower().startswith("python")
        proc.kill()
        proc.wait(5)

    interrupt(original["cpu_pids"][0])
    second = wait_for_cpu_replacement(original, original["cpu_pids"][0])

    def transitions():
        return [
            row["kind"]
            for row in journal_rows(live)
            if row["launch"] == original["launch"] and row["component"] == "worker"
        ]

    wait_until(lambda: "worker_recovered" in transitions())
    assert transitions()[-2:] == ["worker_lost", "worker_recovered"]
    interrupt(second["backend_pid"])

    def replacement():
        current = cli("status")
        if current["state"] == "running" and current["backend_pid"] != second["backend_pid"]:
            return current

    third = wait_until(replacement)
    assert third["supervisor_pid"] == supervisor
    assert not psutil.pid_exists(second["cpu_pids"][0])
    assert cli("restart")["backend_pid"] != third["backend_pid"]
    owned.extend(owner.children(recursive=True))
    stopped = cli("stop")
    assert stopped["state"] == "stopped"
    wait_until(lambda: not any(p.is_running() for p in [owner, *owned]))
    assert all(idle(live / "State" / f"{name}.lock") for name in ("supervisor", "backend"))
    verify_confirmation(live, stopped)
    assert not any(r["component"] == "provider" for r in journal_rows(live))
    assert webview()["state"] == "stopped"
    assert cli("status")["state"] == "stopped"


@pytest.mark.parametrize(("settings", "gib"), [({}, 4), ({"job_memory_limit_gib": 6}, 6)])
def test_job_memory_limit(live, settings, gib):
    import win32job

    if cli("status")["state"] == "running":
        cli("stop")
    path = live / "Config/settings.json"
    original = path.read_bytes()
    config = json.loads(original)
    config.pop("job_memory_limit_gib", None)
    try:
        path.write_text(json.dumps(config | settings))
        running = cli("start")
        pid = running["backend_pid"]
        job = win32job.OpenJobObject(win32job.JOB_OBJECT_QUERY, False, f"Local\\PyPythia-{pid}")
        try:
            info = win32job.QueryInformationJobObject(
                job, win32job.JobObjectExtendedLimitInformation
            )
        finally:
            # Kill-on-close depends on the last handle. Release ours before stopping.
            job.Close()
        flags = info["BasicLimitInformation"]["LimitFlags"]
        assert flags & win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
        assert flags & win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        limit = info["JobMemoryLimit"]
        assert limit == gib * 1024**3
        line = f"pid={pid} launch={running['launch']} job_memory_limit_bytes={limit}"
        assert line.encode() in (live / "Logs/backend.log").read_bytes().splitlines()
    finally:
        path.write_bytes(original)
        if cli("status")["state"] == "running":
            assert cli("stop")["state"] == "stopped"
    for owned_pid in (pid, running["supervisor_pid"], *running["cpu_pids"]):
        wait_until(lambda owned_pid=owned_pid: not psutil.pid_exists(owned_pid))


def test_gpu(live):
    if os.getenv("PYPYTHIA_TEST_GPU") != "1":
        pytest.skip("optional GPU")
    cpu = cli("start")
    enabled = cli("gpu-on")
    try:
        mounted = webview()
        assert mounted["launch"] == cpu["launch"] and not mounted["provider_enabled"]
        assert mounted["gpu_enabled"] and mounted["gpu_pid"] == enabled["gpu_pid"] > 0
        gpu = cli("diagnose", "accelerator", "gpu")
        assert gpu["worker_pid"] == enabled["gpu_pid"]
        assert gpu["checksum"] == cli("diagnose", "control")["checksum"]
    finally:
        after = cli("gpu-off")
    assert after["cpu_pids"] == cpu["cpu_pids"] and not psutil.pid_exists(enabled["gpu_pid"])
    released = webview()
    assert released["launch"] == cpu["launch"] and not released["gpu_enabled"]
    assert released["gpu_pid"] == after["gpu_pid"] == 0
    assert cli("receipt", "accelerator") == gpu
    assert not cli("status")["gpu_enabled"]


def test_database_loss_and_retry(live):
    from backend.adapters.runtime import connection

    running = cli("start")
    db = [sys.executable, "-m", "backend.database"]
    sp.run([*db, "stop"], check=True, timeout=30)
    try:
        assert not cli("status")["database_ready"]
        result = sp.run([BIN, "diagnose", "outage"], capture_output=True, text=True, timeout=10)
        assert result.returncode and "Database unavailable" in result.stderr
        request = json.loads((live / "Requests/request-outage.json").read_text())
    finally:
        sp.run([*db, "start"], check=True, timeout=30)
    assert cli("status")["backend_pid"] == running["backend_pid"]
    missing = sp.run([BIN, "receipt", "unknown"], capture_output=True, timeout=10)
    assert missing.returncode and b"No saved request" in missing.stderr
    assert not (live / "Requests/request-unknown.json").exists()
    for args in [("receipt",), ("receipt", "outage", "cpu")]:
        invalid = sp.run([BIN, *args], capture_output=True, timeout=10)
        assert invalid.returncode == 2 and b"Unexpected arguments" in invalid.stderr
    uncommitted = sp.run([BIN, "receipt", "outage"], capture_output=True, timeout=10)
    assert uncommitted.returncode and b"No committed receipt" in uncommitted.stderr
    assert json.loads((live / "Requests/request-outage.json").read_text()) == request
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM diagnostics WHERE submission_id=%s", (request["submission_id"],)
        ).fetchone()
    assert cli("diagnose", "outage")["submission_id"] == request["submission_id"]


def test_failed_start_requires_reset(live):
    cli("start")
    cli("stop")
    path = live / "Config/settings.json"
    original = path.read_text()
    try:
        path.write_text(json.dumps(json.loads(original) | {"workers": 0}))
        failed = sp.run([BIN, "start"], text=True, capture_output=True, timeout=30)
        assert failed.returncode and "one to four CPU workers" in failed.stderr
    finally:
        path.write_text(original)
    failed_status = cli("status")
    assert failed_status["state"] == "failed"
    verify_confirmation(live, failed_status)
    assert sp.run([BIN, "start"], capture_output=True, timeout=10).returncode
    assert cli("reset")["state"] == "stopped"
    assert cli("start")["state"] == "running"


def test_stale_and_concurrent_repair(live):
    from concurrent.futures import ThreadPoolExecutor

    from backend.adapters.runtime import write

    cli("start")
    cli("stop")
    for status in ("running", "starting", "recovering"):
        write("state.json", dict(state=status, supervisor=os.getpid(), launch="old"))
        before = (live / "State/state.json").read_bytes()
        assert cli("status")["state"] == "stale"
        assert webview()["state"] == "stale"
        assert (live / "State/state.json").read_bytes() == before
        result = sp.run([BIN, "start"], capture_output=True, timeout=5)
        assert result.returncode and b"reset" in result.stderr
        with ThreadPoolExecutor(2) as pool:
            repairs = list(
                pool.map(lambda _: sp.run([BIN, "reset"], capture_output=True, timeout=5), range(2))
            )
        assert sum(p.returncode == 0 for p in repairs) == 1
        assert cli("status")["state"] == "stopped"
    with ThreadPoolExecutor(3) as pool:
        concurrent = list(pool.map(cli, ["start"] * 3))
    assert len({s["supervisor_pid"] for s in concurrent}) == 1
    assert len({s["backend_pid"] for s in concurrent}) == 1


def test_orphan_drain(live):
    original = cli("start")
    owner = psutil.Process(original["supervisor_pid"])
    assert "backend.lifecycle" in owner.cmdline()
    assert Path(owner.environ()["PYPYTHIA_HOME"]) == live.parent
    assert owner.pid in [p.pid for p in psutil.Process(original["backend_pid"]).parents()]
    owner.kill()
    owner.wait(5)
    assert cli("status")["state"] == "stale"
    denied = sp.run([BIN, "reset"], capture_output=True, timeout=5)
    assert denied.returncode and b"backend" in denied.stderr.lower()
    assert psutil.pid_exists(original["backend_pid"])
    assert cli("stop")["state"] == "stopped"
    wait_until(lambda: not psutil.pid_exists(original["backend_pid"]))
    assert webview()["state"] == "stopped"


def test_deployment_conflict(live, monkeypatch):
    original = cli("start")
    with monkeypatch.context() as env:
        env.setenv("ENABLE_PYTHIA_CORE", "true")
        for status in (cli("status"), webview(), cli("status")):
            assert status["state"] == "conflict" and "Configuration conflict" in status["reason"]
        for args in [
            ("diagnose", "wrong-mode"),
            ("receipt", "wrong-mode"),
            ("gpu-on",),
            ("gpu-off",),
        ]:
            p = sp.run([BIN, *args], capture_output=True, timeout=10)
            assert p.returncode and b"Configuration conflict" in p.stderr
        assert not (live / "Requests/request-wrong-mode.json").exists()
    assert cli("status")["backend_pid"] == original["backend_pid"]
    assert cli("diagnose", "correct-mode")["row_count"] == 65536


def test_incompatible_server_gets_no_mutations(live):
    from backend.adapters.native import take_lock
    from backend.adapters.rpc import authenticate, require_metadata, serve
    from backend.adapters.runtime import read, write
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    original = cli("start")
    saved = cli("diagnose", "present")
    cli("stop")
    calls = []
    health = pb.Health(contract_major=2, launch="test", dataset=original["dataset"])

    class Incompatible(api.PlatformServicer):
        def GetHealth(self, request, context):
            return health

        def GetReceipt(self, request, context):
            authenticate(context)
            require_metadata(
                context, "x-pythia-launch", b"test", grpc.StatusCode.FAILED_PRECONDITION
            )
            calls.append("receipt")
            if calls.count("receipt") == 1:
                context.abort(grpc.StatusCode.UNIMPLEMENTED, "Older backend")
            return pb.Receipt(submission_id=str(uuid.uuid4()), row_count=1, worker_pid=1)

        def SetGpu(self, request, context):
            calls.append("gpu")
            return pb.Health()

        def SubmitDiagnostic(self, request, context):
            calls.append("diagnose")
            return pb.Receipt()

    with take_lock("supervisor"), take_lock("backend"):
        server = serve(
            Incompatible(), api.add_PlatformServicer_to_server, read("settings.json")["port"]
        )
        try:
            write("state.json", dict(state="running", launch="test"))
            assert cli("status")["state"] == webview()["state"] == "conflict"
            for args in [("diagnose", "future"), ("receipt", "present"), ("gpu-on",), ("gpu-off",)]:
                p = sp.run([BIN, *args], capture_output=True, timeout=10)
                assert p.returncode and b"Incompatible API" in p.stderr
            assert not calls
            assert not (live / "Requests/request-future.json").exists()
            health.contract_major = 1
            health.launch = "other"
            stale = sp.run([BIN, "receipt", "present"], capture_output=True, timeout=10)
            assert stale.returncode and b"launch changed" in stale.stderr and not calls
            health.launch = "test"
            for message in [b"does not support receipt lookup", b"Invalid receipt"]:
                result = sp.run([BIN, "receipt", "present"], capture_output=True, timeout=10)
                assert result.returncode and message in result.stderr
            assert calls == ["receipt", "receipt"]
            path = live / "Requests/request-present.json"
            assert json.loads(path.read_text())["submission_id"] == saved["submission_id"]
        finally:
            server.stop(0).wait()
            write("state.json", dict(state="stopped", launch="test"))


def test_busy_then_damaged_history_allows_work_recovery_and_stop(live):
    cli("start")
    cli("stop")
    path = live / "State/events.sqlite3"
    with closing(sqlite3.connect(path)) as busy:
        busy.execute("BEGIN EXCLUSIVE")
        running = cli("start")
        assert running["state"] == "running"
        wait_until(lambda: cli("status").get("history_incomplete"))
        first = cli("diagnose", "historybusy")
        assert cli("restart")["backend_pid"] != running["backend_pid"]
        stopped = cli("stop")
        assert stopped["state"] == "stopped" and stopped["history_incomplete"]
    cli("start")
    cli("stop")
    assert sum(r["event_id"] == stopped["transition"]["event_id"] for r in journal_rows(live)) == 1
    bad = b"deliberate-damage" * 128
    path.write_bytes(bad)
    assert cli("start")["state"] == "running"
    assert cli("receipt", "historybusy") == first
    assert cli("stop")["history_incomplete"]
    assert path.read_bytes() == bad
    sp.run([sys.executable, "-m", "backend.lifecycle", "replace-journal"], check=True, timeout=10)
    assert [r["kind"] for r in journal_rows(live)] == ["history_gap"]
    assert cli("start")["history_incomplete"]
    assert cli("receipt", "historybusy") == first
    verify_confirmation(live, cli("stop"))


def test_failed_teardown_drains_test_runtime(live):
    running = cli("start")
    db = [sys.executable, "-m", "backend.database"]
    (live / "State/state.json").write_text("{")
    try:
        with pytest.raises(ExceptionGroup) as caught:
            cleanup(live, db)
        assert len(caught.value.exceptions) == 1
        assert isinstance(caught.value.exceptions[0], json.JSONDecodeError)
        assert not (live.parent / "PostgreSQL/Data/postmaster.pid").exists()
        for pid in (running["backend_pid"], running["supervisor_pid"], *running["cpu_pids"]):
            wait_until(lambda pid=pid: not psutil.pid_exists(pid))
    finally:
        if not (live.parent / "PostgreSQL/Data/postmaster.pid").exists():
            sp.run([*db, "start"], check=True, timeout=30)
