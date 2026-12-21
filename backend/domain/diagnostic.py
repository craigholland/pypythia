"""Infrastructure-free policy for the one supported diagnostic operation."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Diagnostic:
    key: str
    dataset: str
    executor: str

    def validate(self, current: str) -> None:
        if str(UUID(self.key)) != self.key:
            raise ValueError("Expected canonical UUID")
        if self.executor not in {"cpu", "gpu", "extension", "extension-gpu"}:
            raise ValueError("Unknown executor")
        if self.dataset != current:
            raise ValueError("Dataset version mismatch")

    def retry(self, saved: tuple):
        version, executor, *receipt = saved
        if (self.dataset, self.executor) != (version, executor):
            raise ValueError("Submission ID already used for another request")
        return tuple(receipt)
