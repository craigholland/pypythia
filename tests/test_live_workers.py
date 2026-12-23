"""Verify real worker dispatch, backend job limits and both Windows exit paths."""

import importlib.util
import json
import os
import shutil
import subprocess as sp
import sys
from pathlib import Path

import psutil
import pytest
import win32api
import win32con
import win32job
from provider_settings import declaration
from provider_settings import settings as deployment
from test_live import cleanup, cli, wait_until
from test_live_storage import DB, manage

from backend.market_data.fixture import resolve

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)


def install_provider(root, monkeypatch):
    fixtures = Path(__file__).parent / "fixtures"
    shutil.copytree(fixtures / "sample_service", root / "sample_service")
    for name in ("platform_pb2.py", "platform_pb2_grpc.py", "launch_pb2.py"):
        binding = Path("pythia_api/v1") / name
        (root / binding.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(binding, root / binding)


def configure(runtime, tmp_path, monkeypatch):
    env = tmp_path / "separate worker"
    sp.run(
        [
            "uv",
            "sync",
            "--locked",
            "--offline",
            "--no-dev",
            "--link-mode",
            "copy",
            "--python",
            sys.executable,
            "--no-python-downloads",
        ],
        env=os.environ | {"UV_PROJECT_ENVIRONMENT": str(env)},
        check=True,
        timeout=60,
    )
    exe = env / "Scripts/python.exe"
    module = env / "Lib/site-packages/synthetic_checksum.py"
    binding = Path("pythia_api/v1/worker_pb2.py")
    (module.parent / binding.parent).mkdir(parents=True)
    shutil.copyfile(binding, module.parent / binding)
    script = Path(__file__).with_name("synthetic_worker.py").resolve()
    module.write_text("def total(values): return int(values.sum()) + 17\n")
    assert importlib.util.find_spec("synthetic_checksum") is None
    proof = tmp_path / "worker proof.json"
    settings = runtime / "Config/settings.json"
    cfg = json.loads(settings.read_text())
    cfg.update(
        workers=2,
        job_memory_limit_gib=6,
        provider=deployment(
            tmp_path / "provider",
            declaration("quartz", [str(exe), "-I", "-B", str(script), str(proof), "quartz"]),
        ),
    )
    settings.write_text(json.dumps(cfg))
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "true")
    install_provider(tmp_path / "provider", monkeypatch)
    return exe, module, proof


def check_job(backend, processes):
    job = win32job.OpenJobObject(win32job.JOB_OBJECT_QUERY, False, f"Local\\PyPythia-{backend.pid}")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        flags = info["BasicLimitInformation"]["LimitFlags"]
        assert flags & win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
        assert flags & win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        assert not flags & (
            win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK | win32job.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK
        )
        assert info["JobMemoryLimit"] == 6 * 1024**3
        for process in [backend, *processes]:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION, False, process.pid)
            try:
                assert win32job.IsProcessInJob(handle, job), process
            finally:
                handle.Close()
    finally:
        job.Close()  # The observer must not keep this job alive after backend death.


def test_dedicated_worker(tmp_path, monkeypatch):
    runtime, database, datasets = [
        tmp_path / name for name in ("runtime", "cluster", "read location")
    ]
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(runtime))
    monkeypatch.setenv("CUPY_CACHE_DIR", str(tmp_path / "cupy"))
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "false")
    try:
        version = manage("init", "--postgresql", database, "--datasets", datasets)
        exe, module, proof = configure(runtime, tmp_path, monkeypatch)
        status = cli("start")
        assert status["provider_ready"] and len(status["cpu_pids"]) == 2
        regular = cli("diagnose", "built-in")
        assert regular["worker_pid"] in status["cpu_pids"] and regular["checksum"] == 2147450880
        result = cli("diagnose", "configured", "quartz")
        assert result["checksum"] == regular["checksum"] + 17
        assert result["worker_pid"] not in status["cpu_pids"]
        report = json.loads(proof.read_text())
        assert Path(report["dependency"]) == module and Path(report["executable"]) == exe
        assert report["version"] == version and Path(report["path"]) == resolve(datasets, version)
        assert result["worker_pid"] == report["pid"]
        worker = psutil.Process(report["pid"])
        launcher = worker.parent()
        assert Path(worker.exe()).samefile(report["base"])
        assert Path(launcher.exe()).samefile(exe)
        backend = psutil.Process(status["backend_pid"])
        assert launcher.parent() == backend
        assert Path(backend.environ()["PYPYTHIA_RUNTIME"]) == runtime
        assert "PYTHONPATH" not in worker.environ()
        expected = {worker.pid, launcher.pid, *status["cpu_pids"]}
        for pid in status["cpu_pids"]:
            env = psutil.Process(pid).environ()
            assert "PYTHONPATH" not in env and "PYPYTHIA_PROVIDER_ROOT" not in env
        if os.getenv("PYPYTHIA_TEST_GPU") == "1":
            gpu = cli("gpu-on")["gpu_pid"]
            assert gpu and cli("diagnose", "device", "gpu")["worker_pid"] == gpu
            expected.add(gpu)
        children = backend.children(recursive=True)
        assert expected <= {p.pid for p in children}
        check_job(backend, children)
        backend.kill()
        backend.wait(5)
        assert not psutil.wait_procs(children, timeout=5)[1]

        def recovered():
            current = cli("status")
            if current.get("provider_ready") and current["backend_pid"] != backend.pid:
                return current

        fresh = wait_until(recovered, seconds=45)
        child = cli("diagnose", "replacement", "quartz")["worker_pid"]
        children = psutil.Process(fresh["backend_pid"]).children(recursive=True)
        assert child in {p.pid for p in children}
        cli("stop")
        assert not psutil.wait_procs(children, timeout=5)[1]
    finally:
        cleanup(runtime, DB, database)
