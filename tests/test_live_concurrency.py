"""Exercise one busy diagnostic pipe through the real Windows host and PostgreSQL."""

import os
from uuid import uuid4

import grpc
import pytest
from test_live import cleanup, cli, wait_until
from test_live_storage import DB, manage
from test_live_workers import configure

from backend.domain.diagnostic import Diagnostic, Receipt, Stored
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)


def test_busy_worker(tmp_path, monkeypatch):
    runtime, cluster = tmp_path / "runtime", tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    from backend.adapters.rpc import channel, metadata
    from backend.adapters.runtime import connection, read

    try:
        version = manage("init", "--postgresql", cluster, "--datasets", tmp_path / "data")
        _, _, proof = configure(runtime, tmp_path, monkeypatch)
        status = cli("start")
        with channel(read("settings.json")["port"]) as conn, connection() as db:
            stub = api.PlatformStub(conn)
            headers = metadata() + (("x-pythia-launch", status["launch"]),)
            exercise(stub, headers, version, proof, db)
    finally:
        cleanup(runtime, DB, cluster)


def exercise(stub, headers, version, proof, db):
    submit = stub.SubmitDiagnostic
    first = dict(submission_id=str(uuid4()), dataset=version, executor="extension")
    other = first | {"submission_id": str(uuid4())}
    pause, trace = proof.with_suffix(".pause"), proof.with_suffix(".dispatch")
    with pytest.raises(grpc.RpcError) as absent:
        stub.GetReceipt(pb.Submission(**first), metadata=headers, timeout=3)
    assert absent.value.code() == grpc.StatusCode.NOT_FOUND
    assert not trace.exists()
    pause.touch()
    try:
        original = submit.future(pb.Submission(**first), metadata=headers, timeout=10)
        wait_until(trace.exists, seconds=4)
        duplicates = [
            submit.future(pb.Submission(**first), metadata=headers, timeout=10) for _ in range(3)
        ]
        # A short-lived caller can time out without cancelling the others.
        with pytest.raises(grpc.RpcError) as expired:
            submit(pb.Submission(**first), metadata=headers, timeout=0.25)
        assert expired.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        health = stub.GetHealth(pb.Empty(), metadata=headers, timeout=1)
        assert health.database_ready and health.dataset == version
        invalid = grpc.StatusCode.INVALID_ARGUMENT
        for fields, expected in [
            (first | {"executor": "cpu"}, invalid),
            (first | {"dataset": "0" * 64}, invalid),
            (other, grpc.StatusCode.UNAVAILABLE),
        ]:
            with pytest.raises(grpc.RpcError) as error:
                submit(pb.Submission(**fields), metadata=headers, timeout=1)
            assert error.value.code() == expected
        assert not original.done() and not any(call.done() for call in duplicates)
        assert trace.read_text().split() == [first["submission_id"]]
        assert db.execute("SELECT * FROM diagnostics").fetchall() == []
        assert (
            db.execute(
                "SELECT pid FROM pg_stat_activity WHERE datname=current_database() "
                "AND pid<>pg_backend_pid() AND state LIKE 'idle in transaction%'"
            ).fetchall()
            == []
        )
        assert db.execute("SELECT pid FROM pg_locks WHERE locktype='advisory'").fetchall() == []
    finally:
        pause.unlink()

    receipt = original.result(timeout=3)
    assert all(receipt == call.result(timeout=3) for call in duplicates)
    assert stub.GetReceipt(pb.Submission(**first), metadata=headers, timeout=3) == receipt
    assert receipt.submission_id == first["submission_id"]
    assert db.execute(
        "SELECT submission_id::text,row_count,checksum,worker_pid FROM diagnostics"
    ).fetchall() == [
        (receipt.submission_id, receipt.row_count, receipt.checksum, receipt.worker_pid)
    ]
    retried = submit(pb.Submission(**other), metadata=headers, timeout=3)
    assert retried.submission_id == other["submission_id"]
    assert retried.worker_pid == receipt.worker_pid
    assert trace.read_text().split() == [receipt.submission_id, retried.submission_id]

    # Simulate another writer winning after a miss but before our final INSERT.
    from backend.adapters import ledger

    task = Diagnostic(receipt.submission_id, version, "extension")
    assert task.retry(ledger.commit(Stored(task, Receipt(1, 2, 3)))) == Receipt(
        receipt.row_count, receipt.checksum, receipt.worker_pid
    )
    changed = Diagnostic(task.key, version, "extension", b"changed")
    with pytest.raises(ValueError, match="another request"):
        changed.retry(ledger.commit(Stored(changed, Receipt(1, 2, 3))))
    assert db.execute("SELECT count(*) FROM diagnostics").fetchone() == (2,)
