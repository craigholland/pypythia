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
