"""Immutable diagnostic identity, authorization scope and committed results."""

import re
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, eq=False)
class Grant:
    """One provider lifetime. Equal feature sets never confer the same authority."""

    features: tuple[str, ...]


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
        if self.executor not in {"cpu", "gpu", "extension", "extension-gpu"}:
            raise ValueError("Unknown executor")

    def authorize(self, grant: Grant | None) -> None:
        """Require negotiated capabilities and a bounded reference for provider calls."""
        if grant is not None:
            if not 1 <= len(self.input_ref) <= 256:
                raise ValueError("Expected 1 to 256 opaque reference bytes")
            if self.executor not in grant.features:
                raise PermissionError("Worker type was not negotiated")
        elif self.input_ref:
            raise PermissionError("Provider session required")

    def require_active(self, current: str) -> None:
        """Allow fresh work only on the active version. Committed replays bypass this."""
        if self.dataset != current:
            raise ValueError("Dataset version mismatch")

    def retry(self, saved: Stored) -> Receipt:
        """Return the durable winner or raise ValueError for any changed input."""
        if self != saved.request:
            raise ValueError("Submission ID already used for another request")
        return saved.receipt


@dataclass(frozen=True)
class Stored:
    """The request and receipt retained together under one submission ID."""

    request: Diagnostic
    receipt: Receipt
