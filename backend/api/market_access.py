"""Translate authenticated bar and quality requests at the shared native RPC boundary."""

import grpc

from backend.adapters.rpc import authenticate, require_metadata
from backend.domain.errors import CancelledRead, MarketLimit, NoNextQuote, StaleRead, UnknownDataset
from backend.domain.exposure import Period
from backend.domain.market_access import Selection, identifier
from backend.domain.market_replay import Gap
from backend.domain.market_time import Timeframe
from backend.research_engine.market_access import MarketAccess
from backend.research_engine.market_reader import MarketReader
from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as api

_CLOCKS = {
    pb.WEEK_1: Timeframe.WEEK,
    pb.DAY_1: Timeframe.DAY,
    pb.HOUR_4: Timeframe.FOUR_HOURS,
    pb.HOUR_1: Timeframe.HOUR,
    pb.MINUTE_15: Timeframe.FIFTEEN_MINUTES,
    pb.MINUTE_5: Timeframe.FIVE_MINUTES,
}


def _selection(request) -> Selection:
    """Require explicit numeric presence, including a zero cursor or endpoint."""
    bars = isinstance(request, pb.ReadBarsRequest)
    query = request.query if bars else request
    span = query.range
    if (
        not span.HasField("start_utc_us")
        or not span.HasField("end_utc_us")
        or len(request.page.continuation) > 256
    ):
        raise ValueError
    cursor = None
    if bars:
        if not query.cursor.HasField("available_utc_us") or not query.cursor.HasField(
            "source_sequence"
        ):
            raise ValueError
        cursor = (query.cursor.available_utc_us, query.cursor.source_sequence)
    return Selection(
        request.page.request_id,
        query.key.version,
        query.key.instrument,
        query.policy_revision,
        Period(span.start_utc_us, span.end_utc_us),
        request.page.limit,
        tuple(_CLOCKS[c] for c in query.timeframes) if bars else (),
        cursor,
        query.advance_one_quote if bars else False,
    )


def _call(access: MarketAccess, request, context, operation):
    """Bind every page to authenticated launch and hide rejection details from both clients."""
    authenticate(context)
    require_metadata(
        context, "x-pythia-launch", access.launch.encode(), grpc.StatusCode.FAILED_PRECONDITION
    )
    try:
        if request.ByteSize() > 1024 * 1024:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Market request too large")
        page = request.page
        if (
            not identifier(page.request_id)
            or not 1 <= page.limit <= 256
            or len(page.continuation) > 256
        ):
            raise ValueError
        selection = None if isinstance(request, pb.ListDatasetsRequest) else _selection(request)
    except ValueError, KeyError:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid market request")
    try:
        return operation(selection)
    except MarketLimit:
        context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Market read limit reached")
    except CancelledRead:
        context.abort(grpc.StatusCode.CANCELLED, "Market read cancelled")
    except StaleRead:
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Market snapshot expired")
    except UnknownDataset, NoNextQuote:
        context.abort(grpc.StatusCode.NOT_FOUND, "Market version unavailable")
    except Exception:
        context.abort(grpc.StatusCode.PERMISSION_DENIED, "Market read refused")


def guarded_page(access: MarketAccess, request, context, fetch, *, supporting_ranges=None):
    """Exercise the same boundary with an injected reader or extra support calculation."""
    return _call(
        access,
        request,
        context,
        lambda selection: access.read(
            selection, request.page.continuation, fetch, supporting_ranges=supporting_ranges
        ),
    )


def _span(period):
    """Preserve both explicit signed endpoints."""
    return pb.MarketRange(start_utc_us=period.start_us, end_utc_us=period.end_us)


def _cursor(pos):
    """Keep sequence zero present at exact readiness."""
    return pb.MarketCursor(available_utc_us=pos[0], source_sequence=pos[1])


def _header(request, page, revision):
    """Echo the incoming continuation separately from the next one."""
    return pb.MarketPage(
        request=request.page,
        snapshot_id=page.snapshot,
        policy_revision=revision,
        next=page.continuation,
    )


def _bars(request, page):
    """Map the already ordered frame slices without deriving any prices."""
    data = page.data.value
    answer = pb.BarPage(
        page=_header(request, page, request.query.policy_revision),
        query=request.query,
        cursor=_cursor(data.cursor),
        price_scale=data.scale,
    )
    for clock, series in zip(request.query.timeframes, data.series, strict=True):
        if _CLOCKS[clock] != series.clock:
            raise StaleRead
        target = answer.series.add(timeframe=clock, coverage=series.coverage)
        for row in series.rows:
            if isinstance(row, Gap):
                target.gaps.add(
                    range=_span(row.period),
                    known_at=_cursor((row.period.end_us, 0)),
                    reason=row.reason,
                )
            else:
                prices = {
                    name: pb.MarketOhlc(
                        **{
                            field: row.prices[name + "_" + field]
                            for field in ("open", "high", "low", "close")
                        }
                    )
                    for name in ("bid", "ask", "spread")
                }
                target.bars.add(
                    interval=_span(row.period),
                    available=_cursor(row.available),
                    status="FINAL" if row.final else "DEVELOPING",
                    quote_count=row.count,
                    **prices,
                )
    return answer


class Markets(api.MarketDataServicer):
    """Expose one optional market service on the existing authenticated listener."""

    def __init__(self, reader: MarketReader):
        """Bind one caller and launch with independent request IDs per seek."""
        self.reader = reader

    def _serve(self, request, context):
        """Cooperate with gRPC cancellation and reject oversized messages without a body."""

        def check():
            """Stop work only for the RPC being abandoned."""
            if not context.is_active():
                raise CancelledRead

        def execute(selection):
            """Project only the authorized result for this method and page."""
            incoming = request.page
            if selection is None:
                revision, page = self.reader.list_datasets(
                    incoming.request_id, incoming.limit, incoming.continuation, check
                )
                answer = pb.DatasetPage(page=_header(request, page, revision))
                for offer in page.data.value:
                    scope = offer.scope
                    answer.entries.add(
                        key=pb.DatasetKey(version=scope.version, instrument=scope.instrument),
                        development=_span(scope.period),
                        price_scale=offer.scale,
                        calendar_id=scope.calendar,
                        availability_rule=scope.availability,
                    )
            else:
                page = self.reader.read(selection, incoming.continuation, check)
                if selection.clocks:
                    answer = _bars(request, page)
                else:
                    answer = pb.QualityPage(
                        page=_header(request, page, selection.revision),
                        key=request.key,
                        range=request.range,
                    )
                    for report in page.data.value.reports:
                        answer.months.add(
                            range=_span(report.month.period),
                            disposition=report.month.disposition.upper().replace("-", "_"),
                            **report.counts,
                        )
            check()
            if answer.ByteSize() > 1024 * 1024:
                raise MarketLimit
            return answer

        return _call(self.reader.access, request, context, execute)

    ListDatasets = _serve
    InspectQuality = _serve
    ReadBars = _serve
