"""Coordinate one bounded read for all clocks without using a diagnostic worker."""

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import BoundedSemaphore, Lock

from backend.domain.errors import MarketLimit
from backend.domain.market_access import Permit, Position, ReadPolicy, Selection
from backend.domain.market_replay import MarketView, Offer, Report, Series, inspect_month, replay
from backend.research_engine.contracts import MarketRead
from backend.research_engine.market_access import MarketAccess, Page, Slice

type Check = Callable[[], None]


@dataclass(frozen=True)
class Result:
    """A complete cursor-visible selection or a bounded slice of it."""

    scale: int
    cursor: Position | None = None
    series: tuple[Series, ...] = ()
    reports: tuple[Report, ...] = ()

    @property
    def weight(self) -> int:
        """Count retained rows across all clocks, including gaps and inspection."""
        return 1 + len(self.reports) + sum(len(s.rows) for s in self.series)

    def page(self, index: int, limit: int) -> Slice[Result]:
        """Split bars and gaps together per clock while retaining whole-query coverage."""
        start = index * limit
        end = start + limit
        length = max((len(s.rows) for s in self.series), default=len(self.reports))
        if length > 256 * limit:
            raise MarketLimit
        data = Result(
            self.scale,
            self.cursor,
            tuple(replace(s, rows=s.rows[start:end]) for s in self.series),
            self.reports[start:end],
        )
        return Slice(data, self.cursor, end < length)


class MarketReader:
    """Keep a bounded launch-local cache behind the per-page access check."""

    def __init__(
        self,
        access: MarketAccess,
        catalog: Callable[[ReadPolicy, Check], tuple[Offer, ...]],
        open_view: Callable[[Permit, Check], MarketView],
        begin_read: Callable[[Check], MarketRead] | None = None,
    ):
        """Leave capacity for other RPCs by declining excess work without waiting."""
        self.access = access
        self.catalog = catalog
        self.open_view = open_view
        self.begin_read = begin_read
        self._slots = BoundedSemaphore(3)
        self._lock = Lock()
        self._cache: OrderedDict[Permit, Result] = OrderedDict()

    def list_datasets(self, request_id: str, limit: int, token: bytes, check: Check):
        """Issue a catalog page under the same admission limit as price reads."""
        if not self._slots.acquire(blocking=False):
            raise MarketLimit
        try:
            check()
            return self.access.catalog(request_id, limit, token, self.catalog, check)
        finally:
            self._slots.release()

    def read(self, query: Selection, token: bytes, check: Check) -> Page[Result]:
        """Cache only complete, reauthorized results from noncancelled calls."""
        if not self._slots.acquire(blocking=False):
            raise MarketLimit
        pending: tuple[Permit, Result] | None = None

        def fetch(permit: Permit, index: int) -> Slice[Result]:
            """Share an exact selection across read IDs, never launch tokens or page state."""
            nonlocal pending
            key = replace(permit, selection=replace(permit.selection, request_id="cache"))
            with self._lock:
                result = self._cache.get(key)
                if result is not None:
                    self._cache.move_to_end(key)
            if result is None:
                view = self.open_view(permit, scoped)
                calendar = self.access.calendar
                if query.cursor is not None:
                    cursor, series = replay(view, query, calendar, check)
                    result = Result(view.scale, cursor, series)
                else:
                    if len(view.months) > min(512, 256 * query.limit):
                        raise MarketLimit
                    reports = tuple(inspect_month(view, m, calendar, check) for m in view.months)
                    result = Result(view.scale, reports=reports)
                pending = (key, result)
            return result.page(index, query.limit)

        try:
            check()
            call = self.begin_read(check) if self.begin_read else None
            scoped = call if call is not None else check
            try:
                page = self.access.read(query, token, fetch, check=scoped)
            finally:
                if call is not None:
                    call.close()
            check()
            if pending is not None:
                key, result = pending
                with self._lock:
                    self._cache[key] = result
                    while (
                        len(self._cache) > 32 or sum(v.weight for v in self._cache.values()) > 32768
                    ):
                        self._cache.popitem(last=False)
            return page
        finally:
            self._slots.release()
