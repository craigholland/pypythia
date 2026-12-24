"""Bind a private approval to one verified interior defect in a development source."""

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from backend.domain.errors import InvalidReview
from backend.domain.market_quotes import RangeExclusion
from backend.domain.market_time import SourceClock, micros
from backend.market_data.corrections import _table

_COLUMNS = (
    "pair source_sha256 source_rows first_row last_row first_stamp last_stamp "
    "reason status evidence_sha256 approval_ref"
).split()


@dataclass(frozen=True, slots=True, repr=False)
class RangeReview:
    """Keep private approval text out of the published record and diagnostics."""

    pair: str
    source: str
    rows: int
    first: int
    last: int
    begin: str
    end: str
    fields: tuple[str, ...]


def _decisions(records: Iterable[Sequence[str]]) -> tuple[RangeReview, ...]:
    """Reject duplicate or open-ended decisions, including conflicting revisions."""
    seen = set()
    months = set()
    active = []
    try:
        for fields in records:
            pair, source, rows, first, last, begin, end = fields[:7]
            reason, status, evidence, approval = fields[7:]
            key = pair, begin[:6]
            if (
                not re.fullmatch("[A-Z]{6}", pair)
                or not re.fullmatch("[0-9a-f]{64}", source)
                or source in seen
                or key in months
                or not all(re.fullmatch("[1-9][0-9]{0,9}", n) for n in (rows, first, last))
                or not 1 < int(first) < int(last) < int(rows)
                or not all(re.fullmatch("[0-9]{8} [0-9]{4}00(?:000)?", s) for s in (begin, end))
                or begin[:6] != end[:6]
                or datetime.fromisoformat(begin[:15]) > datetime.fromisoformat(end[:15])
                or reason != "minute-precision-mixed-order"
                or status not in ("approved", "provisional", "rejected", "unresolved")
            ):
                raise InvalidReview
            seen.add(source)
            months.add(key)
            if status == "approved":
                if (
                    not re.fullmatch("[0-9a-f]{64}", evidence)
                    or not approval.strip()
                    or not approval.isprintable()
                ):
                    raise InvalidReview
                active.append(
                    RangeReview(
                        pair, source, int(rows), int(first), int(last), begin, end, tuple(fields)
                    )
                )
    except AttributeError, TypeError, ValueError:
        raise InvalidReview from None
    return tuple(sorted(active, key=lambda r: r.source))


def load_ranges(directory: Path) -> tuple[RangeReview, ...]:
    """Snapshot only explicit approvals. Missing optional input grants no exclusions."""
    return _decisions(_table(directory, "range-exclusions.csv", _COLUMNS, optional=True))


def select_range(
    reviews: tuple[RangeReview, ...], pair: str, month: str, source: str
) -> RangeReview | None:
    """Reconstruct approvals and require matching logical and physical identities."""
    checked = _decisions(r.fields for r in reviews)
    if checked != reviews:
        raise InvalidReview
    selected = None
    for review in checked:
        matches = (review.pair, review.begin[:6]) == (pair, month)
        if matches != (review.source == source):
            raise InvalidReview
        if matches:
            selected = review
    return selected


class RangeCheck:
    """Require intact anchors, an isolated time interval and both raw column directions."""

    def __init__(self, review: RangeReview, clock: SourceClock):
        """Bound the excluded labels without assigning an exact second to any quote."""
        try:
            start = clock.instant(datetime.fromisoformat(review.begin[:15]))
            end = clock.instant(datetime.fromisoformat(review.end[:15])) + timedelta(minutes=1)
        except ValueError, OverflowError:
            raise InvalidReview from None
        if (
            not clock.reviewed(start)
            or not clock.reviewed(end - timedelta(microseconds=1))
            or start >= end
        ):
            raise InvalidReview
        record = dict(zip(_COLUMNS, review.fields, strict=True))
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        self.start = start
        self.end = end
        self.gap = RangeExclusion(
            review.rows,
            review.first,
            review.last,
            review.begin,
            review.end,
            micros(start),
            micros(end),
            record["reason"],
            record["status"],
            digest,
            record["evidence_sha256"],
        )
        self._directions: set[bool] = set()
        self._prior = self.gap.start_us

    def check_retained(self, number: int, at: datetime) -> None:
        """Reject a raw or corrected observation that would overlap or cross the gap."""
        gap = self.gap
        if number < gap.first_row and micros(at) < gap.start_us:
            return
        if number > gap.last_row and micros(at) >= gap.end_us:
            return
        raise InvalidReview

    def skip(
        self, number: int, stamp: str, at: datetime, left: Decimal, right: Decimal, volume: Decimal
    ) -> bool:
        """Check every original row before allowing its exclusion from research."""
        gap = self.gap
        if not gap.first_row <= number <= gap.last_row:
            self.check_retained(number, at)
            return False
        if (
            (number == gap.first_row and stamp != gap.first_stamp)
            or (number == gap.last_row and stamp != gap.last_stamp)
            or stamp[13:] not in ("00", "00000")
            or not self._prior <= micros(at) < gap.end_us
            or left <= 0
            or right <= 0
            or volume < 0
        ):
            raise InvalidReview
        self._prior = micros(at)
        if left != right:
            self._directions.add(left < right)
        return True

    def finish(self, retained: int) -> RangeExclusion:
        """Withhold the record until original counts and mixed signs reconcile."""
        if retained + self.gap.count != self.gap.source_rows or len(self._directions) != 2:
            raise InvalidReview
        return self.gap
