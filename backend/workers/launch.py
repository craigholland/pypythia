"""Fixed executables, private pipes and a kill-on-close subtree for each worker."""

import os
import subprocess as sp
import sys
from contextlib import suppress
from pathlib import Path

import psutil
import win32api
import win32con
import win32job

from backend.adapters.runtime import HERE


def registry(enabled: bool, configured: object) -> dict[str, list[str]]:
    """Build fixed command vectors, rejecting missing or invalid extension executables."""
    commands = {"cpu": [sys.executable, "-B", "-m", "backend.worker", "cpu"]}
    gpu = Path(os.getenv("PYPYTHIA_GPU_PYTHON", ""))
    if gpu.is_absolute() and gpu.suffix.lower() == ".exe" and gpu.is_file():
        commands["gpu"] = [str(gpu), "-B", "-m", "backend.worker", "gpu"]
    if not enabled:
        return commands
    if not isinstance(configured, dict) or "extension" not in configured:
        raise ValueError("Provider requires worker_commands.extension in settings.json")
    for kind, argv in configured.items():
        if kind not in {"extension", "extension-gpu"}:
            raise ValueError("Unknown configured worker type")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv)
        ):
            raise ValueError("Expected a worker command argument list")
        exe = Path(argv[0])
        if not exe.is_absolute() or exe.suffix.lower() != ".exe" or not exe.is_file():
            raise ValueError("Expected an absolute worker executable")
        commands[kind] = argv.copy()
    return commands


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
