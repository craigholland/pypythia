"""Separate Windows roots and an interrupted submission across a dataset change."""

import json
import os
import stat
import subprocess as sp
import sys
import uuid

import grpc
import psutil
import pytest
from test_live import BIN, cleanup, cli, lose_reply, wait_for_cpu_replacement, webview

from backend.market_data import fixture

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)
DB = [sys.executable, "-m", "backend.database"]


def manage(*args, error=False):
    result = sp.run([*DB, *args], capture_output=True, text=True, timeout=60)
    if error:
        assert result.returncode != 0, result.stdout
        return result.stderr
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().splitlines()[-1]


def check_publications(runtime, datasets, first):
    selected = runtime / "Config/active.json"
    before = selected.read_bytes()
    assert json.loads(before)["version"] == first
    second = manage("publish", "--offset", "1")
    assert first != second
    for version in (first, second):
        path = fixture.resolve(datasets, version)
        assert path == datasets / "Published" / version / "sample.parquet"
        assert not path.stat().st_mode & stat.S_IWRITE
    assert "already published" in manage("publish", "--offset", "1", error=True)
    assert selected.read_bytes() == before
    manage("activate", "0" * 64, error=True)
    assert selected.read_bytes() == before
    # Damage only a throwaway third publication to test activation's integrity guard.
    corrupt = manage("publish", "--offset", "2")
    target = fixture.resolve(datasets, corrupt)
    target.chmod(stat.S_IWRITE)
    target.write_bytes(b"corrupt")
    assert "integrity" in manage("activate", corrupt, error=True)
    assert selected.read_bytes() == before
    manage("activate", second)
    return second


def check_rejections(saved, original, current):
    from backend.adapters.rpc import channel, metadata
    from backend.adapters.runtime import read
    from pythia_api.v1 import platform_pb2 as pb
    from pythia_api.v1 import platform_pb2_grpc as api

    with channel(read("settings.json")["port"]) as conn:
        stub = api.PlatformStub(conn)

        def reject(changes, launch, code, detail):
            with pytest.raises(grpc.RpcError) as rejected:
                stub.SubmitDiagnostic(
                    pb.Submission(**(saved | changes)),
                    metadata=metadata() + (("x-pythia-launch", launch),),
                    timeout=3,
                )
            assert rejected.value.code() == code
            assert detail in rejected.value.details()

        invalid = grpc.StatusCode.INVALID_ARGUMENT
        reject({}, original["launch"], grpc.StatusCode.FAILED_PRECONDITION, "Backend changed")
        reject({"executor": "gpu"}, current["launch"], invalid, "another request")
        reject({"dataset": current["dataset"]}, current["launch"], invalid, "another request")
        reject({"submission_id": str(uuid.uuid4())}, current["launch"], invalid, "version mismatch")


def check_replay(runtime, label, saved, worker_pid, original, second):
    from backend.adapters.runtime import connection

    key = saved["submission_id"]
    query = "SELECT xmin, * FROM diagnostics WHERE submission_id=%s"
    with connection() as db:
        before = db.execute(query, (key,)).fetchall()
        assert len(before) == 1
        current = cli("restart")
        assert current["launch"] != original["launch"]
        assert current["dataset"] == webview()["dataset"] == second
        receipt = cli("receipt", label)
        assert receipt == cli("diagnose", label)
        assert receipt == dict(
            submission_id=key, worker_pid=worker_pid, row_count=65536, checksum=2147450880
        )
        wrong = sp.run([BIN, "diagnose", label, "gpu"], capture_output=True, timeout=10)
        assert wrong.returncode and b"already bound" in wrong.stderr
        assert json.loads((runtime / "Requests" / f"request-{label}.json").read_text()) == saved
        check_rejections(saved, original, current)
        assert db.execute(query, (key,)).fetchall() == before
        fresh = cli("diagnose", "next")
        assert fresh["checksum"] == 2147450880 + 65536
        assert fresh["worker_pid"] in current["cpu_pids"]
        assert db.execute(
            "SELECT dataset FROM diagnostics WHERE submission_id=%s", (fresh["submission_id"],)
        ).fetchone() == (second,)


def test_retry_across_activation(tmp_path, monkeypatch):
    runtime = tmp_path / "control" / "my runtime"
    pg = tmp_path / "database" / "cluster"
    datasets = tmp_path / "fixtures" / "versions"
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "false")
    monkeypatch.setenv("WEBVIEW2_USER_DATA_FOLDER", str(tmp_path / "webview"))
    try:
        first = manage("init", "--postgresql", pg, "--datasets", datasets)
        cfg = json.loads((runtime / "Config/settings.json").read_text())
        assert cfg["roots"] == dict(
            runtime=str(runtime), postgresql=str(pg), datasets=str(datasets)
        )
        assert (pg / "Data/postmaster.pid").is_file()
        original = cli("start")
        assert original["dataset"] == first
        label, saved, worker_pid = lose_reply(runtime)
        assert saved["dataset"] == first
        second = check_publications(runtime, datasets, first)

        # A replacement before restart must still get the launch's original assignment.
        worker = psutil.Process(worker_pid)
        assert original["backend_pid"] in [p.pid for p in worker.parents()]
        worker.kill()
        worker.wait(5)
        assert wait_for_cpu_replacement(original, worker_pid)["dataset"] == first
        assert cli("diagnose", "replacement")["checksum"] == 2147450880
        check_replay(runtime, label, saved, worker_pid, original, second)
        cli("stop")
        manage("stop")
        manage("start")
        assert cli("start")["dataset"] == second
    finally:
        cleanup(runtime, DB, pg)

    runtime.rename(tmp_path / "retired")
    assert (pg / "Data/PG_VERSION").is_file() and not (pg / "Data/postmaster.pid").exists()
    for version in (first, second):
        assert fixture.resolve(datasets, version).is_file()


def test_disconnect_around_receipt_commit(tmp_path, monkeypatch):
    from contextlib import contextmanager

    import psycopg

    from backend.adapters import ledger
    from backend.domain.diagnostic import Diagnostic, Receipt, Stored
    from backend.domain.errors import CommitUncertain

    runtime, cluster = tmp_path / "runtime", tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))

    transaction = psycopg.Connection.transaction

    @contextmanager
    def interrupted(db):
        with transaction(db) as tx:
            yield tx
            # The INSERT returned a row count, but no COMMIT has been sent.
            db.close()

    @contextmanager
    def lost_reply(db):
        with transaction(db) as tx:
            yield tx
        raise psycopg.OperationalError("lost acknowledgement")

    try:
        version = manage("init", "--postgresql", cluster, "--datasets", tmp_path / "data")
        request = Diagnostic(str(uuid.uuid4()), version, "cpu")
        candidate = Stored(request, Receipt(65536, 2147450880, 42))
        for fault, expected in ((interrupted, None), (lost_reply, candidate)):
            with monkeypatch.context() as patch:
                patch.setattr(psycopg.Connection, "transaction", fault)
                with pytest.raises(CommitUncertain):
                    ledger.commit(candidate)
            assert ledger.lookup(request.key) == expected
        # Retrying a competing computation after a lost reply preserves the first PID.
        assert ledger.commit(Stored(request, Receipt(65536, 2147450880, 43))) == candidate
    finally:
        cleanup(runtime, DB, cluster)
