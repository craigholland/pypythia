"""Point-in-time execution availability, separate from durable receipt history."""

from dataclasses import dataclass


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
