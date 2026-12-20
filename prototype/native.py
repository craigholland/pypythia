"""Windows-only lifetime and telemetry helpers."""

import ctypes
import msvcrt
import os

import win32api
import win32job
import win32ts

from common import HOME


def take_lock(name):
    f = (HOME / (name + ".lock")).open("a+b")
    f.seek(0)
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


def session_state():
    # WTSInfoEx (25), Win11 x64. Level 1 union is aligned to eight bytes.
    ptr = ctypes.c_void_p()
    size = ctypes.c_ulong()
    wts = ctypes.windll.wtsapi32
    session = win32ts.ProcessIdToSessionId(os.getpid())
    if not wts.WTSQuerySessionInformationW(
        None, session, 25, ctypes.byref(ptr), ctypes.byref(size)
    ):
        return "unknown"
    try:
        if (
            size.value < 20
            or ctypes.c_uint.from_address(ptr.value).value != 1
            or ctypes.c_uint.from_address(ptr.value + 8).value != session
        ):
            return "unknown"
        return {0: "locked", 1: "unlocked"}.get(
            ctypes.c_uint.from_address(ptr.value + 16).value, "unknown"
        )
    finally:
        wts.WTSFreeMemory(ptr)


def contain():
    # Assign this backend before creating any children. No handle inheritance.
    job = win32job.CreateJobObject(None, f"Local\\PyPythia-{os.getpid()}")
    kind = win32job.JobObjectExtendedLimitInformation
    cfg = win32job.QueryInformationJobObject(job, kind)
    cfg["BasicLimitInformation"]["LimitFlags"] = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
    )
    cfg["JobMemoryLimit"] = 4 * 1024**3
    win32job.SetInformationJobObject(job, kind, cfg)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    return job.Detach()  # Keep the handle until OS teardown, including abnormal exit.
