"""Permanent metadata shared by the four instruments, independent of data publication."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

INSTRUMENTS = ("EURGBP", "EURUSD", "USDJPY", "USDCHF")


class Routine(StrEnum):
    """Already permitted operations that never create a permanent access event."""

    DEVELOPMENT = "development"
    SURVEY = "survey"
    IMPORT = "import"
    INTEGRITY = "integrity"


class Reason(StrEnum):
    """Closed vocabulary. No free-form payload, chart content or price information."""

    PROTECTED = "protected"
    VALIDATION = "validation"
    UNKNOWN = "unknown"
    MIXED = "mixed"
    EVALUATION = "evaluation"
    ACCIDENTAL = "accidental"
    MANUAL = "manual"
    UNCERTAIN = "uncertain"

    @property
    def decision(self) -> str:
        """Derive the only valid decision for this reason."""
        if self in (Reason.PROTECTED, Reason.VALIDATION, Reason.UNKNOWN, Reason.MIXED):
            return "refused"
        return "opened"


@dataclass(frozen=True)
class Period:
    """Half-open UTC microseconds in the one shared FX group."""

    start_us: int
    end_us: int

    def __post_init__(self) -> None:
        """Reject empty intervals, booleans, floats and unrepresentable times."""
        if not (_instant(self.start_us) and _instant(self.end_us) and self.start_us < self.end_us):
            raise ValueError("Invalid UTC exposure interval")

    def overlaps(self, other: Period) -> bool:
        """Test intersection without rounding to a day or including an adjacent interval."""
        return self.start_us < other.end_us and other.start_us < self.end_us


def _instant(value: int) -> bool:
    """Require signed Unix microseconds representable by the wire and database."""
    return type(value) is int and -(2**63) <= value < 2**63


@dataclass(frozen=True)
class AccessEvent:
    """One immutable attempt. A retry must retain all fields, including its observation time."""

    event_id: UUID
    caller: str
    instrument: str
    period: Period
    version: str
    split_revision: str
    occurred_us: int
    reason: Reason

    def __post_init__(self) -> None:
        """Validate bounded opaque identifiers and reject unsupported groups or decisions."""
        if not (
            isinstance(self.event_id, UUID)
            and self.event_id.int
            and self.instrument in INSTRUMENTS
            and isinstance(self.period, Period)
            and _instant(self.occurred_us)
            and isinstance(self.reason, Reason)
            and all(
                isinstance(s, str) and s.isprintable() and s.strip() and len(s.encode()) <= 128
                for s in (self.caller, self.version, self.split_revision)
            )
        ):
            raise ValueError("Invalid exposure metadata")


@dataclass(frozen=True)
class Checkpoint:
    """Last verified prefix of the independent record, retained in database backups."""

    sequence: int
    digest: str


@dataclass(frozen=True)
class AccessHistory:
    """One point-in-time observation. No snapshot confers permission to read protected data."""

    events: tuple[AccessEvent, ...]
    checkpoint: Checkpoint | None = None

    def opened(self, period: Period) -> bool:
        """Find known openings by overlap across every pair, version and split.

        False means no opening in this copy. It cannot certify missing or unverified history.
        """
        return any(
            event.reason.decision == "opened" and event.period.overlaps(period)
            for event in self.events
        )
