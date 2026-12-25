"""Prove unattended TLS rotation with the Windows supervisor, both clients and a provider."""

import json
import os
import subprocess as sp
import sys
import uuid
from datetime import UTC, datetime, timedelta

import grpc
import psutil
import pytest
from test_live import cleanup, cli, wait_until, webview
from test_live_provider import request, row
from test_live_storage import DB, manage
from test_live_workers import configure

from backend.adapters import loopback
from backend.adapters.paths import credential
from backend.adapters.rpc import channel, metadata
from backend.adapters.runtime import read
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)

# Inject only in this supervisor process. No runtime test flag, system clock
# adjustment or override of TLS validation in the server or either client.
SUPERVISOR = """
import sys
from datetime import datetime, timedelta
from pathlib import Path
from backend.adapters import lifecycle, runtime

runtime.limit_threads()
initial = datetime.fromisoformat(sys.argv[1])
trigger = Path(sys.argv[2])
lifecycle.utc_now = lambda: initial + timedelta(minutes=int(trigger.exists()))
lifecycle.supervise(True)
"""


def install_at(issued):
    key, cert = loopback.tls_identity(issued)
    credential("tls.key").write_bytes(key)
    credential("tls.pem").write_bytes(cert)
    return cert


def ready_after(previous):
    status = read("state.json")
    assert status["state"] != "failed"
    return status if status["state"] == "running" and status["launch"] != previous else None


def assert_old_authority_rejected(port, old_pin, old_launch):
    with channel(port, old_pin) as stale, pytest.raises(grpc.RpcError) as failure:
        api.PlatformStub(stale).GetHealth(pb.Empty(), metadata=metadata(), timeout=3)
    assert failure.value.code() == grpc.StatusCode.UNAVAILABLE

    with channel(port) as current:
        stub = api.PlatformStub(current)
        with pytest.raises(grpc.RpcError) as denied:
            stub.SetGpu(
                pb.GpuRequest(enabled=True),
                metadata=metadata() + (("x-pythia-launch", old_launch),),
                timeout=3,
            )
        assert denied.value.code() == grpc.StatusCode.FAILED_PRECONDITION
        with pytest.raises(grpc.RpcError) as unauthorized:
            stub.GetHealth(pb.Empty(), metadata=(("authorization", "wrong"),), timeout=3)
        assert unauthorized.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_unattended_renewal_and_expired_restart(tmp_path, monkeypatch):
    runtime, database = tmp_path / "control", tmp_path / "cluster"
    root, trigger = tmp_path / "provider", tmp_path / "advance-clock"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    monkeypatch.setenv("WEBVIEW2_USER_DATA_FOLDER", str(tmp_path / "webview"))
    supervisor = None
    try:
        version = manage("init", "--postgresql", database, "--datasets", tmp_path / "data")
        configure(runtime, tmp_path, monkeypatch)
        settings = read("settings.json")
        now = datetime.now(UTC).replace(microsecond=0)
        old_pin = install_at(now - timedelta(days=12) + timedelta(minutes=1))
        user = metadata()
        supervisor = sp.Popen(
            [sys.executable, "-B", "-c", SUPERVISOR, now.isoformat(), trigger],
            stdin=sp.DEVNULL,
            creationflags=sp.CREATE_NO_WINDOW | sp.CREATE_BREAKAWAY_FROM_JOB,
        )
        wait_until(lambda: (runtime / "State/state.json").exists() and ready_after(None))
        first = cli("status")
        assert first["provider_ready"] and first["launch"] == webview()["launch"]
        assert credential("tls.pem").read_bytes() == old_pin
        saved = cli("diagnose", "existing", "quartz")
        plan = dict(key=str(uuid.uuid4()), dataset=version, worker="quartz", ref="00ff")
        original = request(root, plan)
        assert "worker" in original
        prior = row(plan["key"])
        provider = psutil.Process(json.loads((root / "identity.json").read_text())["pid"])
        backend = psutil.Process(first["backend_pid"])

        # Both native clients have exited. Only the supervisor sees the time step.
        trigger.touch()
        replacement = wait_until(lambda: ready_after(first["launch"]), seconds=45)
        assert replacement["failures"] == []
        assert not backend.is_running() and not provider.is_running()
        new_pin = credential("tls.pem").read_bytes()
        assert old_pin != new_pin
        second = cli("status")
        assert second["launch"] == replacement["launch"] == webview()["launch"]
        assert second["supervisor_pid"] == first["supervisor_pid"]
        assert second["provider_ready"] and read("settings.json") == settings
        assert_old_authority_rejected(settings["port"], old_pin, first["launch"])
        if user != metadata():
            pytest.fail("Renewal unexpectedly changed the user token")
        assert cli("receipt", "existing") == saved
        assert request(root, plan) == original and row(plan["key"]) == prior
        assert "worker" in request(root, plan | {"key": str(uuid.uuid4())})

        assert cli("stop")["state"] == "stopped"
        assert supervisor.wait(timeout=10) == 0
        expired = install_at(datetime.now(UTC) - timedelta(days=15))
        assert cli("status")["state"] == webview()["state"] == "stopped"
        assert credential("tls.pem").read_bytes() == expired
        restarted = cli("start")
        assert restarted["provider_ready"] and restarted["launch"] != second["launch"]
        assert credential("tls.pem").read_bytes() != expired
        assert cli("receipt", "existing") == saved
        assert read("settings.json") == settings
    finally:
        try:
            cleanup(runtime, DB, database)
        finally:
            if supervisor is not None:
                supervisor.wait(timeout=15)
