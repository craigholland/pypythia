"""Write bounded synthetic market partitions and verify every decoded row."""

import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from backend.adapters.backup_files import file_digest
from backend.domain.market_bars import PERIOD_IDS

_BATCH = 16384
_I = pa.int64()
_U = pa.uint64()
_S = pa.string()
TICKS = pa.schema(
    [
        ("available_us", _I),
        ("source_sequence", _U),
        ("bid", _I),
        ("ask", _I),
        ("volume", _S),
        ("source_sha256", _S),
        ("source_row", _U),
        ("raw_timestamp", _S),
        ("fractional_digits", pa.uint8()),
        ("exact_duplicate", pa.bool_()),
    ]
)
BARS = pa.schema(
    [
        ("timeframe", _S),
        ("start_us", _I),
        ("end_us", _I),
        ("available_us", _I),
        ("available_sequence", _U),
        ("first_us", _I),
        ("last_us", _I),
        ("quote_count", _U),
        ("coverage", _S),
        *(
            (f"{name}_{field}", _I)
            for name in ("bid", "ask", "spread")
            for field in ("open", "high", "low", "close")
        ),
    ]
)
SCHEMAS = {"ticks": TICKS, "bars": BARS}
WRITER = f"pyarrow-{pa.__version__}/market-v1"


class _Partition:
    """Buffer at most one row group per open partition."""

    def __init__(self, stack: ExitStack, path: Path, schema: pa.Schema):
        """Create a fresh partition inside the private stage."""
        path.parent.mkdir(exist_ok=True)
        self.path = path
        self.schema = schema
        self.writer = stack.enter_context(
            pq.ParquetWriter(path, schema, compression="zstd", write_page_checksum=True)
        )
        self.count = 0
        self.pending: list[dict] = []
        self.expected = hashlib.sha256()
        self.start = 2**63
        self.end = -(2**63)

    def add(self, row: dict, start: int, end: int) -> None:
        """Keep the full observation or bar interval with its partition."""
        self.start = min(self.start, start)
        self.end = max(self.end, end)
        self.count += 1
        self.pending.append(row)
        if len(self.pending) == _BATCH:
            self.flush()

    def flush(self) -> None:
        """Serialize a typed batch in declared column order without a dataframe index."""
        if self.pending:
            batch = pa.RecordBatch.from_pylist(self.pending, schema=self.schema)
            self.expected.update(batch.serialize().to_pybytes())
            self.writer.write_batch(batch)
            self.pending.clear()

    def verify(self) -> dict:
        """Flush to storage and require the complete ordered Arrow stream to round trip."""
        with self.path.open("rb+") as stream:
            os.fsync(stream.fileno())
        observed = hashlib.sha256()
        with pq.ParquetFile(self.path, page_checksum_verification=True) as reader:
            if reader.schema_arrow != self.schema or reader.metadata.num_rows != self.count:
                raise ValueError("Invalid market partition")
            for batch in reader.iter_batches(batch_size=_BATCH, use_threads=False):
                observed.update(batch.serialize().to_pybytes())
        if self.expected.digest() != observed.digest():
            raise ValueError("Market partition failed row verification")
        self.path.chmod(stat.S_IREAD)
        period = self.path.parent.name
        return dict(
            name=self.path.name,
            period_id=period,
            access=period.split("-")[0],
            start_us=self.start,
            end_us=self.end,
            rows=self.count,
            sha256=file_digest(self.path),
            row_sha256=observed.hexdigest(),
        )


@contextmanager
def partitions(stage: Path, month: str, inventory: list[dict]) -> Iterator:
    """Group only one class, period, output kind and reporting month into each file."""
    groups: dict[tuple[str, str], _Partition] = {}
    with ExitStack() as stack:

        def append(period: str, kind: str, row: dict, start: int, end: int) -> None:
            """Choose a destination from fixed identities only."""
            if period not in PERIOD_IDS:
                raise ValueError("Unassigned period")
            if (period, kind) not in groups:
                path = stage / period / f"{kind}-{month}.parquet"
                groups[period, kind] = _Partition(stack, path, SCHEMAS[kind])
            groups[period, kind].add(row, start, end)

        yield append
        for part in groups.values():
            part.flush()
    for key in sorted(groups):
        inventory.append(groups[key].verify())
