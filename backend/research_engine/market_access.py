"""Authorize chart and inspection pages before consulting a snapshot, cache or file."""

from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Never
from uuid import UUID, uuid4, uuid5

from backend.domain.errors import (
    ExposureFailure,
    MarketLimit,
    ReadDenied,
    StaleRead,
    UnknownDataset,
)
from backend.domain.exposure import AccessEvent, Period, Reason
from backend.domain.market_access import (
    Development,
    Permit,
    Position,
    ReadPolicy,
    Selection,
    identifier,
)
from backend.domain.market_replay import Offer
from backend.domain.market_time import ARCHIVE_RULE, AVAILABILITY_RULE, FxCalendar
from backend.research_engine.exposure import Exposure

_REFUSALS = UUID("1e34a85c-a5f0-4ef9-80f4-0ad50ee3763a")


@dataclass(frozen=True)
class Slice[T]:
    """A bounded reader result. The step position must stay fixed across all pages."""

    value: T
    cursor: Position | None = None
    more: bool = False


@dataclass(frozen=True)
class Page[T]:
    """One authorized result bound to a launch-local snapshot."""

    data: Slice[T]
    snapshot: str
    continuation: bytes


@dataclass
class _Snapshot:
    """Remember bindings and offsets only. Never retain prices in the authorization layer."""

    permit: Permit
    identity: str = field(default_factory=lambda: uuid4().hex)
    tokens: list[bytes] = field(default_factory=lambda: [b""])
    cursor: Position | None = None
    complete: bool = False


@dataclass
class _Catalog:
    """Keep the immutable price-free selection even if a new version appears."""

    policy: ReadPolicy
    limit: int
    offers: tuple[Offer, ...]
    identity: str = field(default_factory=lambda: uuid4().hex)
    tokens: list[bytes] = field(default_factory=lambda: [b""])


class MarketAccess:
    """Serve one authenticated principal on one launch using an independent local policy."""

    def __init__(
        self,
        caller: str,
        launch: str,
        calendar: FxCalendar,
        policy: Callable[[], ReadPolicy | None],
        resolve: Callable[[str, str, Callable[[], None] | None], Development | None],
        evidence: Exposure,
        now_us: Callable[[], int],
        observed_us: Callable[[UUID], int | None],
    ):
        """Inject price-free lookups only. Never acquire an audit lock for an allowed request."""
        if not identifier(caller) or not identifier(launch):
            raise ValueError("Missing authenticated market identity")
        self.caller = caller
        self.launch = launch
        self.calendar = calendar
        self.policy = policy
        self.resolve = resolve
        self.evidence = evidence
        self.now_us = now_us
        self.observed_us = observed_us
        self._refusals = Lock()
        self._guard = Lock()
        self._reads: OrderedDict[str, _Snapshot] = OrderedDict()
        self._catalogs: OrderedDict[str, _Catalog] = OrderedDict()
        self._attempts: OrderedDict[UUID, AccessEvent] = OrderedDict()

    def catalog(
        self,
        request_id: str,
        limit: int,
        token: bytes,
        load: Callable[[ReadPolicy, Callable[[], None]], tuple[Offer, ...]],
        check: Callable[[], None],
    ) -> tuple[str, Page[tuple[Offer, ...]]]:
        """Authorize the list independently, pin order once and validate every continuation."""
        approval = self.policy()
        if not approval:
            raise ReadDenied
        with self._guard:
            existing = self._catalogs.get(request_id)
            if request_id in self._reads or (existing is None and token):
                raise StaleRead
        if existing is None:
            offers = load(approval, check)
            if len(offers) > min(1024, 256 * limit):
                raise MarketLimit
            existing = _Catalog(approval, limit, offers)
        check()
        if self.policy() != approval:
            raise StaleRead
        with self._guard:
            if request_id in self._reads:
                raise StaleRead
            state = self._catalogs.setdefault(request_id, existing)
            if len(self._catalogs) > 16:
                self._catalogs.popitem(last=False)
            if state.policy != approval or state.limit != limit or token not in state.tokens:
                raise StaleRead
            index = state.tokens.index(token)
            start = index * limit
            more = start + limit < len(state.offers)
            if more and index + 1 == len(state.tokens):
                state.tokens.append(uuid4().bytes)
            data = Slice(state.offers[start : start + limit], more=more)
            return approval.revision, Page(
                data, state.identity, state.tokens[index + 1] if more else b""
            )

    def _deny(self, query: Selection, span: Period, reason: Reason, revision: str) -> Never:
        """Persist only a refusal. An unavailable local writer cannot change the outcome."""
        key = uuid5(_REFUSALS, repr((self.caller, self.launch, query, span, reason, revision)))
        with self._refusals:
            if key not in self._attempts:
                try:
                    original = self.observed_us(key)
                except ExposureFailure, OSError:
                    raise ReadDenied from None
                self._attempts[key] = AccessEvent(
                    key,
                    self.caller,
                    query.instrument,
                    span,
                    query.version,
                    revision,
                    self.now_us() if original is None else original,
                    reason,
                )
                if len(self._attempts) > 1024:
                    self._attempts.popitem(last=False)
            # A writer stall must never hold the window registry lock.
            try:
                self.evidence.record(self._attempts[key])
            except OSError, ExposureFailure:
                raise ReadDenied from None
        raise ReadDenied

    def _permit(
        self, query: Selection, continuation: bytes, check: Callable[[], None] | None
    ) -> Permit:
        """Check the shared split before disclosing version existence or retry state."""
        try:
            span = query.contributions(self.calendar)
        except ValueError, OverflowError:
            self._deny(query, query.period, Reason.UNKNOWN, "unknown")
        try:
            current = self.policy()
        except OSError, ValueError, ExposureFailure:
            current = None
        if current is None:
            self._deny(query, span, Reason.UNKNOWN, "unknown")
        reason = current.refusal(span)
        if reason is not None:
            self._deny(query, span, reason, current.revision)
        if current.revision != query.revision:
            raise StaleRead
        # Scope precedes retry conflicts. Conflicts precede version discovery.
        with self._guard:
            if query.request_id in self._catalogs:
                raise StaleRead
            prior = self._reads.get(query.request_id)
            if prior is None:
                if continuation:
                    raise StaleRead
            elif prior.permit.selection != query or continuation not in prior.tokens:
                raise StaleRead
        try:
            dataset = self.resolve(query.version, query.instrument, check)
            # The catalog round trip may have blocked while approval was withdrawn.
            after = self.policy()
        except OSError, ValueError, ExposureFailure:
            self._deny(query, span, Reason.UNKNOWN, current.revision)
        if after is None:
            self._deny(query, span, Reason.UNKNOWN, current.revision)
        if after != current:
            reason = after.refusal(span)
            if reason is not None:
                self._deny(query, span, reason, after.revision)
            raise StaleRead
        if dataset is None:
            raise UnknownDataset
        if dataset.availability not in (AVAILABILITY_RULE, ARCHIVE_RULE) or dataset != Development(
            query.version,
            query.instrument,
            current.revision,
            current.development,
            self.calendar.identity,
            dataset.availability,
            "development",
            "development",
        ):
            self._deny(query, span, Reason.UNKNOWN, current.revision)
        return Permit(self.caller, self.launch, query, span, dataset)

    def read[T](
        self,
        query: Selection,
        continuation: bytes,
        fetch: Callable[[Permit, int], Slice[T]],
        *,
        supporting_ranges: Callable[[Selection], Iterable[Period]] | None = None,
        check: Callable[[], None] | None = None,
    ) -> Page[T]:
        """Check the full contribution before resolving the token, and recheck before delivery.

        The fetch adapter receives only the authorized development projection.
        No file, page lookup, cache access or next-tick search may precede it.
        """
        if supporting_ranges is not None:
            try:
                query = replace(query, support=(*query.support, *supporting_ranges(query)))
            except Exception:
                # A valid wire date need not fit the server calendar. Fail closed
                # on every unresolved support range, including adapter faults.
                self._deny(query, query.period, Reason.UNKNOWN, query.revision)
        permit = self._permit(query, continuation, check)
        if check:
            check()
        with self._guard:
            if query.request_id in self._catalogs:
                raise StaleRead
            state = self._reads.get(query.request_id)
            if state is None:
                if continuation:
                    raise StaleRead
                state = _Snapshot(permit)
                self._reads[query.request_id] = state
                if len(self._reads) > 256:
                    self._reads.popitem(last=False)
            if state.permit != permit or continuation not in state.tokens:
                raise StaleRead
            index = state.tokens.index(continuation)

        try:
            data = fetch(permit, index)
        except OSError, ReadDenied:
            self._deny(query, permit.contributing, Reason.UNKNOWN, permit.dataset.revision)
        if check:
            check()
        if self._permit(query, continuation, check) != permit:
            raise StaleRead
        if check:
            check()
        if query.advance:
            if (
                data.cursor is None
                or query.cursor is None
                or data.cursor <= query.cursor
                or not query.period.start_us <= data.cursor[0] < query.period.end_us
            ):
                raise StaleRead
        elif data.cursor != query.cursor:
            raise StaleRead

        with self._guard:
            if self._reads.get(query.request_id) is not state:
                raise StaleRead
            if state.complete or len(state.tokens) > 1:
                if state.cursor != data.cursor:
                    raise StaleRead
            if index == len(state.tokens) - 1 and not state.complete:
                state.cursor = data.cursor
                if data.more:
                    if len(state.tokens) >= 256:
                        raise StaleRead
                    state.tokens.append(uuid4().bytes)
                else:
                    state.complete = True
            if data.more != (index + 1 < len(state.tokens)):
                raise StaleRead
            return Page(data, state.identity, state.tokens[index + 1] if data.more else b"")
