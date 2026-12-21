"""Request a diagnostic from the separate provider, across real TLS and PostgreSQL."""

import json
import os
import shutil
import sys
import uuid
from pathlib import Path

import grpc
import psutil
import pytest
from test_live import cleanup, cli, wait_until
from test_live_storage import DB, manage
from test_live_workers import configure

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)


def request(root, plan):
    # This file is only a trigger for the standalone fixture. The RPC originates there.
    path = root / uuid.uuid4().hex
    path.write_text(json.dumps(plan))
    path.rename(path.with_suffix(".request"))
    reply = path.with_suffix(".reply")
    wait_until(reply.exists)
    return json.loads(reply.read_text())


def row(key):
    from backend.adapters.runtime import connection

    with connection() as db:
        return db.execute(
            "SELECT xmin,dataset,executor,input_ref,worker_pid,checksum FROM diagnostics WHERE submission_id=%s",
            (key,),
        ).fetchone()


def test_round_trip(tmp_path, monkeypatch):
    runtime = tmp_path / "control"
    database = tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "false")
    from backend.adapters.rpc import channel, metadata
    from backend.adapters.runtime import connection, read

    try:
        dataset = manage("init", "--postgresql", database, "--datasets", tmp_path / "data")
        disabled = cli("start")
        key = str(uuid.uuid4())
        port = read("settings.json")["port"]
        with channel(port) as conn, pytest.raises(grpc.RpcError) as denied:
            api.ProviderGatewayStub(conn).SubmitDiagnostic(
                pb.ProviderSubmission(
                    submission_id=key, dataset=dataset, worker_type="extension", input_ref=b"a"
                ),
                timeout=4,
                metadata=metadata() + (("x-pythia-launch", disabled["launch"]),),
            )
        assert denied.value.code() == grpc.StatusCode.UNAUTHENTICATED and row(key) is None
        original = cli("diagnose", "legacy")
        cli("stop")
        # Model the previous development schema in this disposable database.
        with connection() as db:
            db.execute("ALTER TABLE diagnostics RENAME COLUMN input_ref TO old_ref")
        manage("upgrade")
        manage("upgrade")

        _, _, proof = configure(runtime, tmp_path, monkeypatch)
        root = Path(os.environ["PYPYTHIA_PROVIDER_ROOT"])
        status = cli("start")
        assert status["provider_ready"] and cli("diagnose", "legacy") == original
        plan = dict(key=key, dataset=dataset, worker="extension", ref="00ff0a")
        trace = proof.with_suffix(".dispatch")
        for changes, code in [
            (dict(worker="cpu"), "PERMISSION_DENIED"),
            (dict(worker=sys.executable), "INVALID_ARGUMENT"),
            (dict(worker="extension-gpu"), "PERMISSION_DENIED"),
            (dict(ref=""), "INVALID_ARGUMENT"),
            (dict(ref="aa" * 257), "INVALID_ARGUMENT"),
            (dict(dataset="0" * 64), "INVALID_ARGUMENT"),
        ]:
            assert request(root, plan | changes) == {"error": code}
            assert row(key) is None and not trace.exists()

        report = json.loads(proof.read_text())
        receipt = request(root, plan)
        assert receipt == dict(key=key, worker=report["pid"], rows=65536, checksum=2147450900)
        original_row = row(key)
        assert original_row[1:] == (
            dataset,
            "extension",
            bytes.fromhex(plan["ref"]),
            report["pid"],
            receipt["checksum"],
        )
        assert request(root, plan) == receipt
        for changes in (dict(ref="00ff0b"), dict(dataset="b" * 64)):
            assert request(root, plan | changes) == {"error": "INVALID_ARGUMENT"}
        with channel(port) as conn, pytest.raises(grpc.RpcError) as conflict:
            api.PlatformStub(conn).SubmitDiagnostic(
                pb.Submission(submission_id=key, dataset=dataset, executor="extension"),
                metadata=metadata() + (("x-pythia-launch", status["launch"]),),
                timeout=4,
            )
        assert conflict.value.code() == grpc.StatusCode.INVALID_ARGUMENT

        new_version = manage("publish", "--offset", "1")
        manage("activate", new_version)
        current = cli("restart")
        assert current["dataset"] == new_version and current["launch"] != status["launch"]
        assert request(root, plan) == receipt
        assert row(key) == original_row
        assert trace.read_text().splitlines() == [f"{key} 00ff0a"]

        ident = json.loads((root / "identity.json").read_text())
        assert ident["dataset"] == new_version
        provider = psutil.Process(ident["pid"])
        assert Path(provider.cwd()) == root and current["backend_pid"] in [
            p.pid for p in provider.parents()
        ]
        named = cli("diagnose", "before-loss", "extension")
        before_loss = trace.read_bytes()
        (root / "incompatible").touch()
        provider.kill()
        provider.wait(5)
        wait_until(lambda: not cli("status")["provider_ready"])
        assert cli("diagnose", "unrelated")["checksum"] == 2147516416
        wait_until(lambda: "Incompatible" in cli("status")["provider_status"])
        assert cli("receipt", "before-loss") == named
        assert trace.read_bytes() == before_loss
        assert cli("status")["backend_pid"] == current["backend_pid"]
        assert cli("diagnose", "still-available")["checksum"] == 2147516416
        cli("stop")
    finally:
        cleanup(runtime, DB, database)


@pytest.mark.skipif(os.getenv("PYPYTHIA_TEST_GPU") != "1", reason="optional provider GPU")
def test_gpu_round_trip(tmp_path, monkeypatch):
    runtime = tmp_path / "control"
    database = tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    monkeypatch.setenv("CUPY_CACHE_DIR", str(tmp_path / "cupy"))
    try:
        dataset = manage("init", "--postgresql", database, "--datasets", tmp_path / "data")
        configure(runtime, tmp_path, monkeypatch)
        root = Path(os.environ["PYPYTHIA_PROVIDER_ROOT"])
        (root / "gpu").touch()
        # Keep the shared CUDA installation immutable. Stage this peer beside its bindings.
        worker = tmp_path / "cuda"
        binding = Path("pythia_api/v1/worker_pb2.py")
        (worker / binding.parent).mkdir(parents=True)
        shutil.copyfile(binding, worker / binding)
        script = worker / "synthetic_worker.py"
        shutil.copyfile(Path(__file__).with_name(script.name), script)
        (worker / "synthetic_checksum.py").write_text(
            "import cupy as cp\ndef total(values): return int(cp.asarray(values).sum().item()) + 23\n"
        )
        proof = worker / "proof.json"
        path = runtime / "Config/settings.json"
        settings = json.loads(path.read_text())
        settings["worker_commands"]["extension-gpu"] = [
            os.environ["PYPYTHIA_GPU_PYTHON"],
            "-B",
            "-E",
            "-s",
            str(script),
            str(proof),
            "gpu",
        ]
        path.write_text(json.dumps(settings))
        assert cli("start")["provider_ready"]
        plan = dict(key=str(uuid.uuid4()), dataset=dataset, worker="extension-gpu", ref="12")
        assert request(root, plan) == {"error": "UNAVAILABLE"} and row(plan["key"]) is None
        built_in = cli("gpu-on")["gpu_pid"]
        result = request(root, plan)
        assert result["worker"] == json.loads(proof.read_text())["pid"] != built_in
        assert result["checksum"] == 2147450904
        assert request(root, plan | dict(worker="extension")) == {"error": "INVALID_ARGUMENT"}
        assert not cli("gpu-off")["gpu_pid"]
        assert request(root, plan) == result
        assert (
            request(root, plan | dict(worker="extension", key=str(uuid.uuid4())))["checksum"]
            == 2147450898
        )
    finally:
        cleanup(runtime, DB, database)
