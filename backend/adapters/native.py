"""Windows-only lifetime and telemetry helpers."""

import msvcrt
import os

import win32api
import win32job

from backend.adapters.paths import runtime_root


def take_lock(name, root=None):
    """Return an open lock handle for the caller to retain, or None on contention."""
    f = ((root or runtime_root()) / "State" / (name + ".lock")).open("a+b")
    f.seek(0)
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    # A read of byte zero fails with ERROR_LOCK_VIOLATION while we own it.
    # Observers need neither a write handle nor a competing lock.
    if os.fstat(f.fileno()).st_size == 0:
        f.write(b"1")
        f.flush()
    return f


def contain(limit_bytes: int) -> int:
    """Bind this process and descendants to a kill-on-close job and verify its byte limit."""
    # Assign this backend before creating any children. No handle inheritance.
    job = win32job.CreateJobObject(None, f"Local\\PyPythia-{os.getpid()}")
    kind = win32job.JobObjectExtendedLimitInformation
    cfg = win32job.QueryInformationJobObject(job, kind)
    cfg["BasicLimitInformation"]["LimitFlags"] = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
    )
    cfg["JobMemoryLimit"] = limit_bytes
    win32job.SetInformationJobObject(job, kind, cfg)
    applied = win32job.QueryInformationJobObject(job, kind)
    flags = applied["BasicLimitInformation"]["LimitFlags"]
    if not flags & win32job.JOB_OBJECT_LIMIT_JOB_MEMORY or applied["JobMemoryLimit"] != limit_bytes:
        raise ValueError("Windows did not apply the configured job memory limit")
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    job.Detach()  # Keep the handle until OS teardown, including abnormal exit.
    return applied["JobMemoryLimit"]
