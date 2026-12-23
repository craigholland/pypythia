"""Immutable diagnostic identity, authorization scope and committed results."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from backend.domain.capacity import WorkerType


@dataclass(frozen=True)
class Caller:
    """Durable scope derived from authentication, independent of a session lifetime."""

    scope: str
    provider_id: str | None = None


DESKTOP = Caller("desktop")
WORKER_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


@dataclass(frozen=True, eq=False)
class Grant:
    """One provider lifetime. Equal feature sets never confer the same authority."""

    features: tuple[str, ...]
    provider_id: str


@dataclass(frozen=True)
class Receipt:
    """Observed row count, integer sum and original computing worker's process ID."""

    rows: int
    checksum: int
    pid: int


@dataclass(frozen=True)
class Diagnostic:
    """Bind a canonical UUID to immutable inputs, including any opaque provider bytes."""

    key: str
    dataset: str
    executor: str
    input_ref: bytes = b""

    def validate(self) -> None:
        """Reject malformed identity, content digest or executor with ValueError."""
        if str(UUID(self.key)) != self.key:
            raise ValueError("Expected canonical UUID")
        if not re.fullmatch("[0-9a-f]{64}", self.dataset):
            raise ValueError("Expected a SHA-256 dataset version")
        if not WORKER_KEY.fullmatch(self.executor):
            raise ValueError("Unknown executor")

    def caller(self, grant: Grant | None) -> Caller:
        """Validate caller-specific inputs without requiring fresh execution rights."""
        if grant is not None:
            if not grant.provider_id:
                raise PermissionError("Provider identity required")
            if not 1 <= len(self.input_ref) <= 256:
                raise ValueError("Expected 1 to 256 opaque reference bytes")
            return Caller("provider", grant.provider_id)
        if self.input_ref:
            raise PermissionError("Provider session required")
        return DESKTOP

    def authorize_dispatch(
        self, registry: Mapping[str, WorkerType], grant: Grant | None, active: Grant | None
    ) -> None:
        """Check a fresh request against worker attributes and current capabilities.

        The caller's grant must still be live. A desktop request uses the
        active provider's negotiated types without inheriting provider scope.
        """
        worker = registry.get(self.executor)
        if grant is not None and (
            grant is not active
            or self.executor not in grant.features
            or worker is None
            or not worker.provider
            or not worker.accepts_input_ref
        ):
            raise PermissionError("Worker type was not negotiated")
        if worker is None:
            raise ValueError("Unknown executor")
        if worker.provider and (active is None or self.executor not in active.features):
            raise RuntimeError("Required capability unavailable")

    def require_active(self, current: str) -> None:
        """Allow fresh work only on the active version. Committed replays bypass this."""
        if self.dataset != current:
            raise ValueError("Dataset version mismatch")

    def retry(self, saved: Stored, caller: Caller = DESKTOP) -> Receipt:
        """Require the authenticated scope and every original input before returning a winner."""
        if saved.caller != caller:
            raise PermissionError("Receipt belongs to another caller")
        if self != saved.request:
            raise ValueError("Submission ID already used for another request")
        return saved.receipt


@dataclass(frozen=True)
class Stored:
    """The request and receipt retained together under one submission ID."""

    request: Diagnostic
    receipt: Receipt
    caller: Caller = DESKTOP
