"""Operational failures callers can act on, independent of drivers and transports."""


class Draining(RuntimeError):
    """The host is closing or the authenticated provider instance is no longer live."""


class Unavailable(RuntimeError):
    """A worker could not be reserved. No command was sent on that pipe."""


class StorageFailure(RuntimeError):
    """A receipt operation failed without an ambiguous commit acknowledgement."""


class UpgradeRequired(StorageFailure):
    """The installed receipt schema lacks a required field."""


class CommitUncertain(RuntimeError):
    """A write may have committed. Only a retry with the original identity is safe."""


class HistoryUnavailable(RuntimeError):
    """The operational journal cannot currently supply a trustworthy page."""


class ExposureFailure(RuntimeError):
    """Permanent evidence is unavailable, inconsistent or not confirmed durable."""


class ExposureConflict(ExposureFailure):
    """A stable event ID is already bound to a different observation."""


class CursorAhead(ValueError):
    """A cursor cannot be ahead of the journal in its own generation."""


class ReadDenied(RuntimeError):
    """The complete market contribution could not be authorized."""


class StaleRead(RuntimeError):
    """The policy, snapshot or original read identity no longer matches."""


class UnknownDataset(RuntimeError):
    """No immutable version exists within the already authorized scope."""


class MarketLimit(RuntimeError):
    """The read exceeds an admission, working-set or page limit."""


class CancelledRead(RuntimeError):
    """The requesting client is no longer waiting for this result."""


class NoNextQuote(RuntimeError):
    """The authorized query has no position strictly after the cursor."""


class InvalidReview(ValueError):
    """An import correction could not be verified against the reviewed input."""

    def __init__(self) -> None:
        """Keep private paths, values and reference metadata out of diagnostics."""
        super().__init__("Invalid correction review")
