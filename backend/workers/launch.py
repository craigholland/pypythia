"""Fixed executables, private pipes and a kill-on-close subtree for each worker."""

import os
import subprocess as sp
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import psutil
import win32api
import win32con
import win32job

from backend.adapters.runtime import HERE
from backend.domain.capacity import WorkerType
from backend.domain.diagnostic import WORKER_KEY


@dataclass(frozen=True)
class ProviderLaunch:
    """Operator-approved service command and durable owner for one deployment."""

    identity: str
    command: list[str]
    directory: Path


@dataclass(frozen=True)
class Registry:
    """Keep process commands local while exposing native definitions to the engine."""

    types: dict[str, WorkerType]
    commands: dict[str, list[str]]
    provider: ProviderLaunch | None


def _command(argv: object, role: str) -> list[str]:
    """Validate an absolute Windows executable and its fixed argument vector."""
    if (
        not isinstance(argv, list)
        or len(argv) < 2
        or not all(isinstance(a, str) and a.strip() and "\0" not in a for a in argv)
    ):
        raise ValueError(f"Expected {role} command with executable and nonempty arguments")
    exe = Path(argv[0])
    if not exe.is_absolute() or exe.suffix.lower() != ".exe" or not exe.is_file():
        raise ValueError(f"Expected an absolute {role} executable")
    return argv.copy()


def _definition(row: object, limit: int) -> WorkerType:
    """Translate a configured declaration into supported v1 diagnostic requirements."""
    if not isinstance(row, dict):
        raise ValueError("Expected a provider worker definition")
    key, label = row.get("worker_type"), row.get("label")
    if not isinstance(key, str) or not WORKER_KEY.fullmatch(key):
        raise ValueError("Invalid provider worker key")
    if (
        not isinstance(label, str)
        or not label.strip()
        or not label.isprintable()
        or len(label) > 128
    ):
        raise ValueError("Invalid provider worker label")
    cpu, gpu = row.get("cpu_slots"), row.get("gpu_slots")
    memory, vram = row.get("memory_mib"), row.get("vram_mib")
    accepts = row.get("accepts_input_ref")
    if (
        type(cpu) is not int
        or type(gpu) is not int
        or type(memory) is not int
        or type(vram) is not int
        or cpu != 1
        or gpu not in (0, 1)
        or not 1 <= memory <= min(limit, 2**32 - 1)
        or not 0 <= vram < 2**32
        or bool(gpu) != bool(vram)
        or type(accepts) is not bool
    ):
        raise ValueError("Invalid provider worker resources or input support")
    return WorkerType(key, label, memory, vram, provider=True, accepts_input_ref=accepts)


def registry(enabled: bool, configured: object, limit: int) -> Registry:
    """Resolve commands once before launching any child. Ignore disabled settings."""
    types = {"cpu": WorkerType("cpu", "CPU", 256), "gpu": WorkerType("gpu", "GPU", 256, 512)}
    commands = {"cpu": [sys.executable, "-B", "-m", "backend.worker", "cpu"]}
    gpu = Path(os.getenv("PYPYTHIA_GPU_PYTHON", ""))
    if gpu.is_absolute() and gpu.suffix.lower() == ".exe" and gpu.is_file():
        commands["gpu"] = [str(gpu), "-B", "-m", "backend.worker", "gpu"]
    if not enabled:
        return Registry(types, commands, None)
    if not isinstance(configured, dict):
        raise ValueError("Provider required. Configure provider in settings.json")
    argv = _command(configured.get("command"), "provider")
    identity, cwd = configured.get("identity"), configured.get("working_directory")
    if not isinstance(identity, str) or not WORKER_KEY.fullmatch(identity):
        raise ValueError("Expected a stable provider identity")
    if (
        not isinstance(cwd, str)
        or "\0" in cwd
        or not Path(cwd).is_absolute()
        or not Path(cwd).is_dir()
    ):
        raise ValueError("Expected an absolute provider working directory")
    rows = configured.get("workers")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected provider worker definitions")
    for row in rows:
        worker = _definition(row, limit)
        if worker.key in types:
            raise ValueError("Duplicate or reserved worker type")
        commands[worker.key] = _command(row.get("command"), "worker")
        types[worker.key] = worker
    return Registry(types, commands, ProviderLaunch(identity, argv, Path(cwd)))


class Child:
    """A Windows process and its private pipes, contained before the first instruction runs."""

    def __init__(self, argv: list[str], *, provider_root: Path | None = None):
        """Filter the environment and start suspended so job assignment precedes execution."""
        # Inherit the host job. A nested job also lets us retire just this tree,
        # even if a venv launcher exits first. Assign before any user code runs.
        job = win32job.CreateJobObject(None, "")
        info = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, info)
        limits["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, info, limits)
        self.job = job
        if provider_root:
            allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"}
            env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        else:
            env = os.environ.copy()
            for name in (
                "PYTHONPATH",
                "PYTHONHOME",
                "PYPYTHIA_PROVIDER_ROOT",
                "PYPYTHIA_PROVIDER_PYTHON",
            ):
                env.pop(name, None)
        self.proc = sp.Popen(
            argv,
            stdin=sp.PIPE,
            stdout=sp.DEVNULL if provider_root else sp.PIPE,
            cwd=provider_root or HERE.parent,
            env=env,
            creationflags=win32con.CREATE_SUSPENDED,
        )
        try:
            rights = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
            process = win32api.OpenProcess(rights, False, self.proc.pid)
            try:
                win32job.AssignProcessToJobObject(job, process)
            finally:
                process.Close()
            psutil.Process(self.proc.pid).resume()
        except Exception:
            self.proc.kill()
            self.terminate()
            self.close_pipes()
            raise

    def contains(self, pid: int) -> bool:
        """Check that a claimed live PID belongs to this child job, including venv launchers."""
        if not 0 < pid <= 0x7FFFFFFF or self.proc.poll() is not None:
            return False
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION, False, pid)
        try:
            return bool(win32job.IsProcessInJob(process, self.job))
        finally:
            process.Close()

    def terminate(self):
        """Close the kill-on-close job and wait up to four seconds for the launcher."""
        self.job.Close()
        self.proc.wait(timeout=4)

    def close_pipes(self):
        """Release both pipe handles even after a failed stdin flush."""
        if self.proc.stdin:
            # Windows can reject a final flush after a failed write.
            with suppress(OSError):
                self.proc.stdin.close()
        if self.proc.stdout:
            self.proc.stdout.close()
