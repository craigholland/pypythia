"""Snapshot only explicit operator approvals, never comparison feeds or candidate files."""

import csv
import hashlib
import json
import re
import stat
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

from backend.domain.errors import InvalidReview
from backend.domain.market_quotes import SideOrder, SideSwitch
from backend.domain.market_time import SOURCE_ZONE

_COLUMNS = (
    "pair source_sha256 csv_row raw_stamp raw_first raw_second reason "
    "context_file context_locator forexite_low_at_plus5 forexite_high_at_plus5 "
    "status verified_bid verified_ask verified_stamp_utc evidence_url evidence_locator reviewer"
).split()
_LIMIT = 16 * 1024**2
_SIDE_COLUMNS = (
    "pair source_sha256 source_rows switch_row previous_stamp switch_stamp "
    "before after status evidence_sha256 reviewer"
).split()


@dataclass(frozen=True, slots=True, repr=False)
class Correction:
    """One approved physical row. Keep timestamp overrides as absolute UTC instants."""

    pair: str
    source: str
    row: int
    original: tuple[str, str, str]
    prices: tuple[Decimal, Decimal] | None
    instant: datetime | None
    digest: str
    fields: tuple[str, ...]


def _check_evidence(record: dict[str, str]) -> None:
    """Validate the local citation without contacting its host."""
    for key in ("reason", "reviewer", "evidence_locator", "evidence_url"):
        if not record[key].strip() or not record[key].isprintable():
            raise InvalidReview
    url = record["evidence_url"]
    if "\\" in url or any(ch.isspace() for ch in url):
        raise InvalidReview
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.netloc.endswith(":")
        or parsed.port == 0
    ):
        raise InvalidReview
    if ":" not in parsed.hostname:
        labels = parsed.hostname.removesuffix(".").split(".")
        if not all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
            raise InvalidReview


def _approved(record: dict[str, str], row: int) -> Correction:
    """Require canonical positive sides and/or a UTC instant in the original source month."""
    _check_evidence(record)
    left, right = record["verified_bid"], record["verified_ask"]
    prices = None
    if left or right:
        if not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", p) for p in (left, right)):
            raise InvalidReview
        prices = Decimal(left), Decimal(right)
        if not 0 < prices[0] <= prices[1]:
            raise InvalidReview
    original = (record["raw_stamp"], record["raw_first"], record["raw_second"])
    instant = None
    if stamp := record["verified_stamp_utc"]:
        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?Z", stamp
        ):
            raise InvalidReview
        instant = datetime.fromisoformat(stamp)
        # Reject impossible months now. The selected clock makes the exact
        # check once the reviewed development period is available.
        fixed = instant.astimezone(SOURCE_ZONE)
        if original[0][:6] not in (
            fixed.strftime("%Y%m"),
            (fixed + timedelta(hours=1)).strftime("%Y%m"),
        ):
            raise InvalidReview
    if prices is None and instant is None:
        raise InvalidReview
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return Correction(
        record["pair"],
        record["source_sha256"],
        row,
        original,
        prices,
        instant,
        digest,
        tuple(record.values()),
    )


def _decisions(records: Iterable[Sequence[str]]) -> tuple[Correction, ...]:
    """Use one validation path for both CSV inputs and supplied snapshots."""
    seen = set()
    approved = []
    for values in records:
        record = dict(zip(_COLUMNS, values, strict=True))
        pair, source, number = values[:3]
        if (
            not re.fullmatch("[A-Z]{6}", pair)
            or not re.fullmatch("[0-9a-f]{64}", source)
            or not re.fullmatch("[1-9][0-9]{0,9}", number)
            or not re.fullmatch("[0-9]{8} [0-9]{6}(?:[0-9]{3})?", record["raw_stamp"])
            or (source, number) in seen
        ):
            raise InvalidReview
        seen.add((source, number))
        if record["status"] == "approved":
            approved.append(_approved(record, int(number)))
        elif record["status"] not in ("unresolved", "provisional", "rejected"):
            raise InvalidReview
    return tuple(sorted(approved, key=lambda c: (c.source, c.row)))


def _table(
    directory: Path, name: str, columns: list[str], *, optional: bool = False
) -> Iterable[Sequence[str]]:
    """Read bounded plain files only. An absent optional table grants no decisions."""
    path = directory / name
    try:
        if directory.resolve() != directory.absolute() or path.is_symlink():
            raise InvalidReview
        try:
            info = path.lstat()
        except FileNotFoundError:
            if optional and directory.is_dir():
                return
            raise
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise InvalidReview
        with path.open("rb") as f:
            raw = f.read(_LIMIT + 1)
        reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if len(raw) > _LIMIT or next(reader, None) != columns:
            raise InvalidReview
        yield from reader
    except OSError, ValueError, OverflowError, csv.Error:
        raise InvalidReview from None


def load_ledger(directory: Path) -> tuple[Correction, ...]:
    """Require a complete row correction ledger in the chosen directory."""
    try:
        return _decisions(_table(directory, "price-review.csv", _COLUMNS))
    except ValueError, OverflowError:
        raise InvalidReview from None


@dataclass(frozen=True, slots=True, repr=False)
class SideReview:
    """Private anchors for one change of layout in a complete reviewed ZIP."""

    pair: str
    source: str
    rows: int
    previous_stamp: str
    switch_stamp: str
    order: SideSwitch
    fields: tuple[str, ...]


def _side_decisions(records: Iterable[Sequence[str]]) -> tuple[SideReview, ...]:
    """Validate unique source identities and require two nonempty, different layouts."""
    seen_sources = set()
    seen_months = set()
    approved = []
    try:
        for values in records:
            record = dict(zip(_SIDE_COLUMNS, values, strict=True))
            pair, source, rows, switch, previous, stamp = values[:6]
            left, right, status, evidence, reviewer = values[6:]
            key = pair, stamp[:6]
            if (
                not re.fullmatch("[A-Z]{6}", pair)
                or not re.fullmatch("[0-9a-f]{64}", source)
                or source in seen_sources
                or key in seen_months
                or previous[:6] != stamp[:6]
                or not all(
                    re.fullmatch("[0-9]{8} [0-9]{6}(?:[0-9]{3})?", s) for s in (previous, stamp)
                )
                or not all(re.fullmatch("[1-9][0-9]{0,9}", n) for n in (switch, rows))
                or not 1 < int(switch) <= int(rows)
                or left == right
                or status not in ("approved", "provisional", "rejected", "unresolved")
            ):
                raise InvalidReview
            seen_sources.add(source)
            seen_months.add(key)
            before, after = SideOrder(left), SideOrder(right)
            for label in (previous, stamp):
                datetime.fromisoformat(label[:15])
            if status != "approved":
                continue
            if (
                not re.fullmatch("[0-9a-f]{64}", evidence)
                or not reviewer.strip()
                or not reviewer.isprintable()
            ):
                raise InvalidReview
            digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
            order = SideSwitch(int(switch), before, after, digest, evidence)
            approved.append(
                SideReview(pair, source, int(rows), previous, stamp, order, tuple(values))
            )
    except AttributeError, TypeError, ValueError:
        raise InvalidReview from None
    return tuple(sorted(approved, key=lambda r: r.source))


def load_sides(directory: Path) -> tuple[SideReview, ...]:
    """Snapshot the dedicated optional ledger, ignoring candidate and comparison files."""
    return _side_decisions(_table(directory, "side-order-review.csv", _SIDE_COLUMNS, optional=True))


def select_side(
    reviews: tuple[SideReview, ...], pair: str, month: str, source: str
) -> SideReview | None:
    """Rebuild the trusted fields and bind both the logical month and ZIP digest."""
    checked = _side_decisions(r.fields for r in reviews)
    if checked != reviews:
        raise InvalidReview
    selected = None
    for review in checked:
        target = (review.pair, review.switch_stamp[:6]) == (pair, month)
        if target != (review.source == source):
            raise InvalidReview
        if target:
            selected = review
    return selected


def recheck(ledger: tuple[Correction, ...]) -> tuple[Correction, ...]:
    """Reconstruct the approved decisions before using a caller or worker snapshot."""
    try:
        checked = _decisions(c.fields for c in ledger)
    except AttributeError, TypeError, ValueError, OverflowError:
        raise InvalidReview from None
    if checked != ledger:
        raise InvalidReview
    return checked


def select(
    ledger: tuple[Correction, ...], pair: str, month: str, source: str
) -> tuple[Correction, ...]:
    """Require the source hash and logical month to agree in both directions."""
    result = []
    for change in ledger:
        target = change.pair == pair and change.original[0][:6] == month
        if target != (change.source == source):
            raise InvalidReview
        if target:
            result.append(change)
    return tuple(result)
