"""Point-in-time execution availability, separate from durable receipt history."""

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerType:
    """Fixed requirements for one CPU slot and optionally one GPU slot."""

    key: str
    label: str
    memory_mib: int
    vram_mib: int = 0
    provider: bool = False
    accepts_input_ref: bool = False

    @property
    def gpu(self) -> bool:
        """Return whether dispatch requires an enabled GPU."""
        return self.vram_mib > 0


@dataclass(frozen=True)
class RecoveryStatus:
    """Seconds to retry a worker type and whether any sibling can currently serve."""

    kind: str
    reason: str
    seconds: int
    available: bool


@dataclass(frozen=True)
class Capacity:
    """Observed workers and negotiated features. GPU intent survives transient loss."""

    cpu_pids: tuple[int, ...]
    gpu_pid: int
    gpu_enabled: bool
    gpu_configured: bool
    recovery: tuple[RecoveryStatus, ...]
    provider_enabled: bool
    provider_status: str
    features: tuple[str, ...]
    workers: tuple[WorkerType, ...]
    available: frozenset[str]
