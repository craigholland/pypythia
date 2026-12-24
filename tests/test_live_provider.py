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
from provider_settings import declaration
from test_live import cleanup, cli, wait_until
from test_live_storage import DB, manage
from test_live_workers import configure

from backend.adapters.maintenance import administrator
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

    def read_reply():
        # Windows can expose the renamed file before the publisher releases it.
        # Only retry the read. Never issue another diagnostic.
        try:
            return reply.read_text()
        except FileNotFoundError, PermissionError:
            return None

    return json.loads(wait_until(read_reply))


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
    from backend.adapters.runtime import read

    try:
        dataset = manage("init", "--postgresql", database, "--datasets", tmp_path / "data")
        disabled = cli("start")
        key = str(uuid.uuid4())
        port = read("settings.json")["port"]
        with channel(port) as conn, pytest.raises(grpc.RpcError) as denied:
            api.ProviderGatewayStub(conn).SubmitDiagnostic(
                pb.ProviderSubmission(
                    submission_id=key, dataset=dataset, worker_type="quartz", input_ref=b"a"
                ),
                timeout=4,
                metadata=metadata() + (("x-pythia-launch", disabled["launch"]),),
            )
        assert denied.value.code() == grpc.StatusCode.UNAUTHENTICATED and row(key) is None
        original = cli("diagnose", "legacy")
        cli("stop")
        # Model the previous development schema in this disposable database.
        with administrator() as db:
            db.execute("DROP TABLE exposure_events, exposure_checkpoints, market_versions")
            db.execute("DELETE FROM schema_history WHERE version >= 2")
            db.execute("ALTER TABLE diagnostics RENAME COLUMN input_ref TO old_ref")
        manage("upgrade")
        manage("upgrade")

        _, _, proof = configure(runtime, tmp_path, monkeypatch)
        root = tmp_path / "provider"
        status = cli("start")
        assert status["provider_ready"] and cli("diagnose", "legacy") == original
        plan = dict(key=key, dataset=dataset, worker="quartz", ref="00ff0a")
        trace = proof.with_suffix(".dispatch")
        for changes, code in [
            (dict(worker="cpu"), "PERMISSION_DENIED"),
            (dict(worker=sys.executable), "INVALID_ARGUMENT"),
            (dict(worker="prism"), "PERMISSION_DENIED"),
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
            "quartz",
            bytes.fromhex(plan["ref"]),
            report["pid"],
            receipt["checksum"],
        )
        assert request(root, plan) == receipt
        for changes in (dict(ref="00ff0b"), dict(dataset="b" * 64)):
            assert request(root, plan | changes) == {"error": "INVALID_ARGUMENT"}
        with channel(port) as conn, pytest.raises(grpc.RpcError) as conflict:
            api.PlatformStub(conn).SubmitDiagnostic(
                pb.Submission(submission_id=key, dataset=dataset, executor="quartz"),
                metadata=metadata() + (("x-pythia-launch", status["launch"]),),
                timeout=4,
            )
        assert conflict.value.code() == grpc.StatusCode.PERMISSION_DENIED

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
        named = cli("diagnose", "before-loss", "quartz")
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


def test_retired_receipts_and_legacy_upgrade(tmp_path, monkeypatch):
    from backend.adapters.runtime import connection

    runtime, database = tmp_path / "control", tmp_path / "cluster"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    try:
        dataset = manage("init", "--postgresql", database, "--datasets", tmp_path / "data")
        _, _, proof = configure(runtime, tmp_path, monkeypatch)
        root, path = tmp_path / "provider", runtime / "Config/settings.json"
        config = json.loads(path.read_text())
        service = config["provider"]
        worker = service["workers"][0]
        status = cli("start")
        assert status["features"] == ["diagnostic"]
        assert status["worker_catalog"]["types"][-1]["label"] == "Sample quartz"
        desktop = cli("diagnose", "retained", "quartz")
        plan = dict(key=str(uuid.uuid4()), dataset=dataset, worker="quartz", ref="00ff")
        result = request(root, plan)
        assert result["checksum"] == 2147450899
        saved = row(plan["key"])
        trace = proof.with_suffix(".dispatch")
        before = trace.read_bytes()
        with connection() as db:
            assert db.execute(
                "SELECT caller_scope, provider_id FROM diagnostics WHERE submission_id=%s",
                (plan["key"],),
            ).fetchone() == ("provider", "sample-lab")
        cli("stop")
        (root / "renamed").touch()
        worker["worker_type"] = worker["command"][-1] = "basalt"
        path.write_text(json.dumps(config))
        assert cli("start")["provider_ready"]
        assert request(root, plan) == result and row(plan["key"]) == saved
        assert cli("diagnose", "retained", "quartz") == cli("receipt", "retained") == desktop
        assert request(root, plan | dict(key=desktop["submission_id"])) == {
            "error": "PERMISSION_DENIED"
        }
        assert request(root, plan | dict(key=str(uuid.uuid4()))) == {"error": "PERMISSION_DENIED"}
        assert request(root, plan | dict(worker="basalt")) == {"error": "INVALID_ARGUMENT"}
        assert request(root, plan | dict(ref="00fe")) == {"error": "INVALID_ARGUMENT"}
        assert trace.read_bytes() == before
        cli("stop")
        service["identity"] = "different-lab"
        path.write_text(json.dumps(config))
        assert cli("start")["provider_ready"]
        assert request(root, plan) == {"error": "PERMISSION_DENIED"}
        cli("stop")
        with monkeypatch.context() as disabled:
            disabled.setenv("ENABLE_PYTHIA_CORE", "false")
            assert not cli("start")["provider_enabled"]
            assert cli("receipt", "retained") == cli("diagnose", "retained", "quartz") == desktop
            cli("stop")
        # Recreate the released layout and prove upgrade never guesses a provider owner.
        with administrator() as db:
            db.execute("DROP TABLE exposure_events, exposure_checkpoints, market_versions")
            db.execute("DELETE FROM schema_history WHERE version >= 2")
            db.execute("ALTER TABLE diagnostics DROP COLUMN caller_scope, DROP COLUMN provider_id")
        manage("upgrade")
        manage("upgrade")
        service["identity"] = "sample-lab"
        path.write_text(json.dumps(config))
        assert cli("start")["provider_ready"]
        assert request(root, plan) == {"error": "PERMISSION_DENIED"}
        assert row(plan["key"])[1:] == saved[1:]
        assert cli("receipt", "retained") == desktop
        assert trace.read_bytes() == before
        fresh = request(root, plan | dict(worker="basalt", key=str(uuid.uuid4())))
        assert fresh["checksum"] == result["checksum"]
        assert len(trace.read_text().splitlines()) == 3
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
        root = tmp_path / "provider"
        (root / "gpu").touch()
        # Stage the synthetic peer only. Its CUDA interpreter owns the locked bindings.
        worker = tmp_path / "cuda"
        worker.mkdir()
        script = worker / "synthetic_worker.py"
        shutil.copyfile(Path(__file__).with_name(script.name), script)
        (worker / "synthetic_checksum.py").write_text(
            "import cupy as cp\ndef total(values): return int(cp.asarray(values).sum().item()) + 23\n"
        )
        proof = worker / "proof.json"
        path = runtime / "Config/settings.json"
        settings = json.loads(path.read_text())
        settings["provider"]["workers"].append(
            declaration(
                "prism",
                [
                    os.environ["PYPYTHIA_GPU_PYTHON"],
                    "-B",
                    "-E",
                    "-s",
                    str(script),
                    str(proof),
                    "prism",
                ],
                gpu=True,
                memory=512,
            )
        )
        path.write_text(json.dumps(settings))
        assert cli("start")["provider_ready"]
        plan = dict(key=str(uuid.uuid4()), dataset=dataset, worker="prism", ref="12")
        assert request(root, plan) == {"error": "UNAVAILABLE"} and row(plan["key"]) is None
        built_in = cli("gpu-on")["gpu_pid"]
        result = request(root, plan)
        assert result["worker"] == json.loads(proof.read_text())["pid"] != built_in
        assert result["checksum"] == 2147450904
        assert request(root, plan | dict(worker="quartz")) == {"error": "INVALID_ARGUMENT"}
        # Each arbitrary type has independent process replacement and dispatch.
        cpu = cli("diagnose", "first-cpu", "quartz")["worker_pid"]
        for kind, lost, survivor, other in [
            ("prism", result["worker"], cpu, "quartz"),
            ("quartz", cpu, None, "prism"),
        ]:
            process = psutil.Process(lost)
            process.kill()
            process.wait(5)

            def replacement(kind=kind):
                response = cli("status")
                assert response["gpu_pid"] == built_in
                return cli("diagnose", "new-" + kind, kind)["worker_pid"]

            new_pid = wait_until(replacement)
            assert new_pid != lost
            sibling = cli("diagnose", "kept-" + other, other)["worker_pid"]
            if survivor:
                assert sibling == survivor
                replaced_gpu = new_pid
            else:
                assert sibling == replaced_gpu
        assert not cli("gpu-off")["gpu_pid"]
        assert request(root, plan) == result
        assert (
            request(root, plan | dict(worker="quartz", key=str(uuid.uuid4())))["checksum"]
            == 2147450898
        )
    finally:
        cleanup(runtime, DB, database)
