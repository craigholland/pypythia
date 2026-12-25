"""External capabilities required to inspect operational history and run diagnostics."""

from collections.abc import Mapping
from typing import Protocol

from backend.domain.capacity import Capacity, WorkerType
from backend.domain.diagnostic import Diagnostic, Grant, Receipt, Stored
from backend.domain.exposure import AccessEvent, AccessHistory
from backend.domain.history import Cursor, EventPage, FeedStatus


class MarketRead(Protocol):
    """A cancellation check owning resources for at most one market page."""

    def __call__(self) -> None:
        """Raise CancelledRead when the caller is no longer waiting."""
        ...

    def close(self) -> None:
        """Release this call's resources on every exit path."""
        ...


class ExposureStore(Protocol):
    """Local append-only evidence. Failures raise ExposureFailure, never an access grant."""

    def append(self, event: AccessEvent) -> None:
        """Commit once or confirm an identical existing event."""
        ...

    def snapshot(self) -> AccessHistory:
        """Read consistent events and the last verified independent checkpoint."""
        ...

    def accept(self, history: AccessHistory) -> None:
        """Merge all missing events and checkpoint atomically, rejecting identity conflicts."""
        ...


class ExposureMirror(Protocol):
    """Independent, durable evidence outside replaceable backup sets."""

    def merge(self, local: AccessHistory, survivor: AccessHistory | None = None) -> AccessHistory:
        """Verify both prefixes before committing their union, or raise ExposureFailure."""
        ...


class EventHistory(Protocol):
    """Read-only operational history independent of the research database."""

    def status(self) -> FeedStatus:
        """Report the latest availability and known gaps without reading events."""
        ...

    def read(self, limit: int, after: Cursor | None) -> EventPage:
        """Read one bounded snapshot without acknowledging delivery.

        Raises:
            ValueError: The sequence exceeds the current generation's high-water mark.
            HistoryUnavailable: History could not be read safely. Retain the prior cursor.
        """
        ...


class Receipts(Protocol):
    """Durable identity boundary. Each operation releases storage before returning."""

    def ready(self) -> bool:
        """Probe the required schema. Return False on unavailable or obsolete storage."""
        ...

    def lookup(self, key: str) -> Stored | None:
        """Read committed inputs and result by ID, without reserving the submission.

        Returns:
            The durable pair or None when the ID is absent.

        Raises:
            StorageFailure: The store or required schema is unavailable.
        """
        ...

    def commit(self, candidate: Stored) -> Stored:
        """Atomically insert once and return the committed pair, even if another won.

        Args:
            candidate: Completed work whose key can never replace a durable binding.

        Raises:
            StorageFailure: Persistence failed or the committed winner could not be read.
            CommitUncertain: Acknowledgement was lost. Reconcile under the same ID.
        """
        ...


class Executors(Protocol):
    """The host supplies live execution and observations without exposing process handles."""

    @property
    def registry(self) -> Mapping[str, WorkerType]:
        """Return the trusted worker definitions for this launch."""
        ...

    @property
    def grant(self) -> Grant | None:
        """Return the same grant for one live negotiation, or None after revocation."""
        ...

    def capacity(self) -> Capacity:
        """Observe workers and provider availability without waiting for replacement."""
        ...

    def compute(self, task: Diagnostic) -> Receipt:
        """Run one authorized task on its requested worker, without persisting it.

        Raises:
            RuntimeError: No worker accepted the task or the exchange failed.
            TimeoutError: The worker did not answer within its exchange deadline.
        """
        ...

    def set_gpu(self, enabled: bool) -> None:
        """Apply GPU intent, raising ValueError on bad configuration or Draining on stop."""
        ...
