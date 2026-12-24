"""Snapshot only explicit operator approvals, never comparison feeds or candidate files."""

import csv
import hashlib
import json
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path

from backend.domain.errors import InvalidReview
from backend.domain.market_time import SOURCE_ZONE

_COLUMNS = (
    "pair source_sha256 csv_row raw_stamp raw_first raw_second reason "
    "context_file context_locator forexite_low_at_plus5 forexite_high_at_plus5 "
    "status verified_bid verified_ask verified_stamp_utc evidence_url evidence_locator reviewer"
).split()
_LIMIT = 16 * 1024**2


@dataclass(frozen=True, slots=True, repr=False)
class Correction:
    """One approved physical row. Timestamp overrides use the source wall clock internally."""

    pair: str
    source: str
    row: int
    original: tuple[str, str, str]
    prices: tuple[Decimal, Decimal] | None
    wall: datetime | None
    digest: str


def _approved(record: dict[str, str], row: int) -> Correction:
    """Require canonical positive sides and/or a UTC instant in the original source month."""
    if not all(record[k].strip() for k in ("reason", "evidence_locator", "reviewer")):
        raise InvalidReview
    if not re.fullmatch(r"https?://[^\s/]+(?:/\S*)?", record["evidence_url"]):
        raise InvalidReview
    left, right = record["verified_bid"], record["verified_ask"]
    prices = None
    if left or right:
        if not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", p) for p in (left, right)):
            raise InvalidReview
        prices = Decimal(left), Decimal(right)
        if not 0 < prices[0] <= prices[1]:
            raise InvalidReview
    original = (record["raw_stamp"], record["raw_first"], record["raw_second"])
    wall = None
    if stamp := record["verified_stamp_utc"]:
        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?Z", stamp
        ):
            raise InvalidReview
        wall = datetime.fromisoformat(stamp).astimezone(SOURCE_ZONE).replace(tzinfo=None)
        if wall.strftime("%Y%m") != original[0][:6]:
            raise InvalidReview
    if prices is None and wall is None:
        raise InvalidReview
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return Correction(record["pair"], record["source_sha256"], row, original, prices, wall, digest)


def _parse(raw: bytes) -> tuple[Correction, ...]:
    """Validate identity uniqueness before filtering to approved decisions."""
    reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if len(raw) > _LIMIT or next(reader, None) != _COLUMNS:
        raise InvalidReview
    seen = set()
    approved = []
    for values in reader:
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


def load_ledger(directory: Path) -> tuple[Correction, ...]:
    """Read a bounded operator-selected local ledger. Missing or redirected files fail closed."""
    path = directory / "price-review.csv"
    try:
        if directory.resolve() != directory.absolute() or path.is_symlink():
            raise InvalidReview
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise InvalidReview
        with path.open("rb") as f:
            return _parse(f.read(_LIMIT + 1))
    except OSError, ValueError, OverflowError, csv.Error:
        raise InvalidReview from None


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
