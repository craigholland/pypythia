"""Open only catalog-verified, direct development objects of an authorized version."""

import hashlib
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from backend.domain.errors import ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import Permit


@dataclass(frozen=True)
class FileRecord:
    """Trusted file metadata from the local immutable catalog, never the request."""

    version: str
    instrument: str
    access: str
    period_id: str
    bounds: Period
    name: str
    digest: str


@contextmanager
def development_file(datasets: Path, permit: Permit, record: FileRecord, *, check=None):
    """Verify the partition and hash before giving the reader a seekable stream.

    Only canonical publisher names are accepted. Verify and read from the
    same handle. The caller cannot supply a path or widen the approved span.
    """
    scope = permit.dataset
    if (
        record.version != scope.version
        or not re.fullmatch("[a-f0-9]{64}", record.version)
        or record.instrument != scope.instrument
        or record.access != "development"
        or scope.access != record.access
        or record.period_id != "development"
        or scope.period_id != record.period_id
        or record.bounds.start_us < scope.period.start_us
        or record.bounds.end_us > scope.period.end_us
        or not record.bounds.overlaps(permit.contributing)
        or not re.fullmatch(r"(ticks|bars)-[0-9]{6}\.parquet", record.name)
        or not re.fullmatch("[a-f0-9]{64}", record.digest)
    ):
        raise ReadDenied
    try:
        path = datasets / "Markets" / record.version / "development" / record.name
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ReadDenied
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ReadDenied
        stream = path.open("rb")
    except OSError, RuntimeError:
        raise ReadDenied from None
    with stream:
        checksum = hashlib.sha256()
        while block := stream.read(1024 * 1024):
            if check is not None:
                check()
            checksum.update(block)
        if checksum.hexdigest() != record.digest:
            raise ReadDenied
        stream.seek(0)
        yield stream
