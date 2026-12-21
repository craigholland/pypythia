"""Infrastructure-free policy for the one supported diagnostic operation."""

import re
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Diagnostic:
    key: str
    dataset: str
    executor: str
    input_ref: bytes = b""

    def validate(self) -> None:
        if str(UUID(self.key)) != self.key:
            raise ValueError("Expected canonical UUID")
        if not re.fullmatch("[0-9a-f]{64}", self.dataset):
            raise ValueError("Expected a SHA-256 dataset version")
        if self.executor not in {"cpu", "gpu", "extension", "extension-gpu"}:
            raise ValueError("Unknown executor")

    def require_active(self, current: str) -> None:
        if self.dataset != current:
            raise ValueError("Dataset version mismatch")

    def retry(self, saved: tuple):
        version, executor, input_ref, *receipt = saved
        if (self.dataset, self.executor, self.input_ref) != (version, executor, input_ref):
            raise ValueError("Submission ID already used for another request")
        return tuple(receipt)
