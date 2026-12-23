"""Read machine, Windows job and optional device counters without running a worker."""

import ctypes as ct
import os
import time
from collections.abc import Callable
from functools import cache

import psutil
import win32job

from backend.domain.telemetry import Sample

_query_job = ct.WinDLL("kernel32", use_last_error=True).QueryInformationJobObject
_LIMIT_VIOLATION_INFORMATION = 13


class _Usage:
    """Calculate utilization from successive cumulative busy and capacity counters."""

    def __init__(self):
        """Start without a baseline. The first interval has no utilization estimate."""
        self.previous: tuple[float, float] | None = None

    def percent(self, busy: float, capacity: float) -> float | None:
        """Rebase after counter resets and tolerate timer quantization near saturation."""
        previous, self.previous = self.previous, (busy, capacity)
        if previous is None or busy < previous[0] or capacity <= previous[1]:
            return None
        return min(100.0, 100 * (busy - previous[0]) / (capacity - previous[1]))


def _now() -> int:
    """Timestamp the counter read independently of health requests."""
    return time.time_ns() // 1_000_000


def machine_counter() -> Callable[[], Sample]:
    """Create a per-monitor CPU baseline across all logical processors."""
    cpu = _Usage()

    def read() -> Sample:
        """Read busy time and physical RAM. Windows system time includes IRQ and DPC."""
        observed = _now()
        times = psutil.cpu_times(percpu=True)
        busy = sum(t.user + t.system for t in times)
        percent = cpu.percent(busy, busy + sum(t.idle for t in times))
        ram = psutil.virtual_memory()
        return Sample(observed, percent, ram.total - ram.available, ram.total)

    return read


class _JobLimits(ct.Structure):
    """Windows JOBOBJECT_LIMIT_VIOLATION_INFORMATION, including current JobMemory."""

    _fields_ = [
        ("flags", ct.c_uint32 * 2),
        ("io", ct.c_uint64 * 4),
        ("user_time", ct.c_int64 * 2),
        ("job_memory", ct.c_uint64),
        ("notification_limit", ct.c_uint64),
        ("tolerance", ct.c_uint32 * 2),
    ]


def _committed(handle: int) -> int | None:
    """Query current committed bytes, leaving unsupported Windows counters absent."""
    info = _JobLimits()
    if not _query_job(
        ct.c_void_p(handle), _LIMIT_VIOLATION_INFORMATION, ct.byref(info), ct.sizeof(info), None
    ):
        error = ct.get_last_error()
        if error in (50, 87):  # ERROR_NOT_SUPPORTED, ERROR_INVALID_PARAMETER
            return None
        raise ct.WinError(error)
    return info.job_memory


def job_counter(limit: int) -> Callable[[], Sample]:
    """Measure the backend job and descendants against the verified hard byte limit."""
    cpu = _Usage()

    def read() -> Sample:
        """Normalize kernel and user 100 ns ticks to total machine capacity."""
        job = win32job.OpenJobObject(
            win32job.JOB_OBJECT_QUERY, False, f"Local\\PyPythia-{os.getpid()}"
        )
        try:
            observed = _now()
            totals = win32job.QueryInformationJobObject(
                job, win32job.JobObjectBasicAccountingInformation
            )
            busy = totals["TotalUserTime"] + totals["TotalKernelTime"]
            count = psutil.cpu_count()
            percent = cpu.percent(busy, time.monotonic_ns() / 100 * count) if count else None
            committed = _committed(int(job))
            return Sample(observed, percent, committed, limit)
        finally:
            job.Close()

    return read


def _supported(code: int) -> bool:
    """Distinguish permanently unsupported NVML counters from a failed device read."""
    if code == 3:  # NVML_ERROR_NOT_SUPPORTED
        return False
    if code:
        raise OSError("GPU sample unavailable")
    return True


class _DeviceMemory(ct.Structure):
    """NVML v2 separates allocated VRAM from driver and firmware reservations."""

    _fields_ = [
        ("version", ct.c_uint32),
        ("total", ct.c_uint64),
        ("reserved", ct.c_uint64),
        ("free", ct.c_uint64),
        ("used", ct.c_uint64),
    ]


@cache
def _driver():
    """Load the optional system driver on the GPU thread only."""
    return ct.WinDLL("nvml.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32


def gpu_counter() -> Sample | None:
    """Read a single unambiguous whole NVIDIA device without creating a CUDA context.

    Returns:
        A partial sample for missing counters, or None for ambiguous device selection.

    Raises:
        OSError: The driver or a requested measurement is temporarily unavailable.
    """
    if os.getenv("CUDA_VISIBLE_DEVICES", "0") != "0":
        return None
    driver = _driver()
    if driver.nvmlInit_v2():
        raise OSError("Cannot initialize device counters")
    try:
        count = ct.c_uint()
        device = ct.c_void_p()
        if driver.nvmlDeviceGetCount_v2(ct.byref(count)):
            raise OSError("Cannot enumerate device counters")
        if count.value != 1:
            return None
        if driver.nvmlDeviceGetHandleByIndex_v2(0, ct.byref(device)):
            raise OSError("Cannot open device counters")
        rates = (ct.c_uint * 2)()  # nvmlUtilization_t: GPU, memory activity
        memory = _DeviceMemory(version=ct.sizeof(_DeviceMemory) | (2 << 24))
        observed = _now()
        utilization = getattr(driver, "nvmlDeviceGetUtilizationRates", None)
        allocation = getattr(driver, "nvmlDeviceGetMemoryInfo_v2", None)
        usage = utilization and _supported(utilization(device, rates))
        available = allocation and _supported(allocation(device, ct.byref(memory)))
        if not usage and not available:
            return None
        return Sample(
            observed,
            float(rates[0]) if usage and rates[0] <= 100 else None,
            memory.used if available else None,
            memory.total if available else None,
        )
    finally:
        driver.nvmlShutdown()
