"""Operational transitions and exclusive, generation-scoped replay positions."""

import re
from dataclasses import dataclass
from typing import ClassVar, Literal

from backend.domain.diagnostic import WORKER_KEY


@dataclass(frozen=True)
class Transition:
    """A single observation. Reuse this record verbatim when retrying a write."""

    event_id: str
    occurred_at_unix_ms: int
    launch: str
    kind: str
    worker_type: str = ""

    # Fixed codes only. Process output and exception details belong in local logs.
    CODES: ClassVar[dict[str, tuple[str, str]]] = {
        "backend_started": ("supervisor", "info"),
        "backend_recovering": ("supervisor", "warning"),
        "backend_stopped": ("supervisor", "info"),
        "backend_failed": ("supervisor", "error"),
        "worker_lost": ("worker", "warning"),
        "worker_recovered": ("worker", "info"),
        "worker_unavailable": ("worker", "warning"),
        "provider_ready": ("provider", "info"),
        "provider_lost": ("provider", "warning"),
        "provider_unavailable": ("provider", "error"),
        "history_gap": ("journal", "warning"),
    }

    def __post_init__(self):
        """Reject unsafe context before accepting the record for persistence."""
        if not re.fullmatch("[0-9a-f]{32}", self.event_id) or self.kind not in self.CODES:
            raise ValueError("Invalid event identity or kind")
        if not isinstance(self.launch, str) or (
            self.launch and not re.fullmatch("[0-9a-f]{32}", self.launch)
        ):
            raise ValueError("Invalid launch identity")
        if type(self.occurred_at_unix_ms) is not int or not 0 < self.occurred_at_unix_ms < 2**63:
            raise ValueError("Invalid UTC timestamp")
        if self.CODES[self.kind][0] == "worker":
            if not WORKER_KEY.fullmatch(self.worker_type):
                raise ValueError("Invalid worker key")
        elif self.worker_type != "":
            raise ValueError("Unexpected worker context")


@dataclass(frozen=True)
class FeedStatus:
    """Readability and the independent warning that prior observations may be missing."""

    available: bool
    history_incomplete: bool


@dataclass(frozen=True)
class Cursor:
    """The last accepted sequence in one generation, independent of launch identity."""

    generation: str
    sequence: int


@dataclass(frozen=True)
class EventPage:
    """Ordered transitions paired with their sequence in a single journal snapshot."""

    events: tuple[tuple[int, Transition], ...]
    next: Cursor
    has_more: bool
    gap: Literal["", "expired", "replaced", "incomplete"]
