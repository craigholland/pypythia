"""Launch-local resource observations, independent of scheduling and worker eligibility."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Sample:
    """One UTC observation. Missing readings differ from measured zero."""

    observed_at_unix_ms: int
    utilization_percent: float | None
    memory_used_bytes: int | None
    memory_limit_bytes: int | None


@dataclass(frozen=True)
class Telemetry:
    """Latest independent observations from one backend lifetime."""

    launch: str
    machine: Sample | None = None
    job: Sample | None = None
    gpu: Sample | None = None
