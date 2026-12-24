"""Record access outcomes. No method in this module authorizes a protected read."""

from enum import StrEnum
from threading import Lock
from uuid import UUID

from backend.domain.errors import ExposureConflict, ExposureFailure
from backend.domain.exposure import AccessEvent, AccessHistory, Reason, Routine
from backend.research_engine.contracts import ExposureMirror, ExposureStore


class Recorded(StrEnum):
    """Persistence outcomes only. An unconfirmed opening still consumes the affected dates."""

    ROUTINE = "no_record_required"
    REFUSED = "refused"
    REFUSAL_FAILED = "refused_local_write_failed"
    OPENED = "opened_both_confirmed"
    UNCONFIRMED = "opened_unconfirmed"


class Exposure:
    """Keep refusal writes local and mirror them separately from the requesting thread."""

    def __init__(self, local: ExposureStore, mirror: ExposureMirror | None):
        """Bind the local writer and optional independent store without probing either."""
        self.local = local
        self.mirror = mirror
        self._sync = Lock()
        self._unconfirmed: dict[UUID, AccessEvent] = {}

    def record(self, outcome: Routine | AccessEvent) -> Recorded:
        """Observe an already determined outcome. Never return data or authorize a release.

        Refusals return immediately after local persistence. Keep the same event for
        every retry after a timeout or an uncertain acknowledgment. Openings are
        metadata only, including the synthetic evaluation rehearsal.
        """
        if isinstance(outcome, Routine):
            return Recorded.ROUTINE
        if outcome.reason.decision == "refused":
            try:
                self.local.append(outcome)
            except ExposureFailure:
                return Recorded.REFUSAL_FAILED
            return Recorded.REFUSED
        with self._sync:
            if self._unconfirmed.get(outcome.event_id, outcome) != outcome:
                return Recorded.UNCONFIRMED
            try:
                self.local.append(outcome)
            except ExposureConflict:
                return Recorded.UNCONFIRMED
            except ExposureFailure:
                # Even an accidental observation during a local outage counts.
                self._unconfirmed[outcome.event_id] = outcome
                if self.mirror is not None:
                    try:
                        self.mirror.merge(AccessHistory((outcome,)))
                    except ExposureFailure:
                        pass
                return Recorded.UNCONFIRMED
            try:
                merged = self._reconcile()
            except ExposureFailure:
                return Recorded.UNCONFIRMED
            return Recorded.OPENED if outcome in merged.events else Recorded.UNCONFIRMED

    def reconcile(self) -> AccessHistory:
        """Copy the union in both directions without holding a database transaction on disk I/O.

        Raises:
            ExposureFailure: Missing, conflicting or uncertain evidence. Retry by identity.
        """
        with self._sync:
            return self._reconcile()

    def _reconcile(self, survivor: AccessHistory | None = None) -> AccessHistory:
        """Recover pending openings first, then confirm the independent prefix."""
        if self._unconfirmed:
            self.local.accept(AccessHistory(tuple(self._unconfirmed.values())))
            self._unconfirmed.clear()
        if self.mirror is None:
            raise ExposureFailure("Independent exposure record not configured")
        local = self.local.snapshot()
        # A replay can already have a later local tip. Verify both prefixes by
        # identity in one transaction instead of assuming a sequence ordering.
        merged = self.mirror.merge(local, survivor)
        if merged.checkpoint is None:
            raise ExposureFailure("Unverified independent record")
        if local.checkpoint != merged.checkpoint or len(local.events) != len(merged.events):
            self.local.accept(merged)
        return merged

    def restore(
        self, affected: tuple[AccessEvent, ...], *, survivor: AccessHistory | None
    ) -> AccessHistory:
        """Reconcile a stopped restore before activation, preserving any doubtful intervals.

        Args:
            affected: Uncertainty records covering every potentially lost interval.
            survivor: Complete latest local history if independently available. A restored
                snapshot alone cannot establish whether any newer writes were pending.

        Raises:
            ExposureFailure: Evidence is incomplete. Keep the restore fenced and retry
                with the same IDs. Never replace a missing independent record with a new one.
        """
        if not affected or any(event.reason is not Reason.UNCERTAIN for event in affected):
            raise ValueError("Identify the affected periods with stable uncertainty records")
        uncertain = AccessHistory(affected)
        try:
            with self._sync:
                if survivor is None:
                    self.local.accept(uncertain)
                # A newer checkpoint must never hide an incompatible restored prefix.
                return self._reconcile(survivor)
        except ExposureFailure:
            self.local.accept(uncertain)
            raise
