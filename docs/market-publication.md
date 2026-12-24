# Publishing a synthetic market version

The internal `backend.market_publication.publish` operation accepts a
`Publication`, a pinned FX calendar and a stream of [validated months](histdata.md).
Use only synthetic fixtures. The [backend reader](market-reader.md) resolves
registered versions under a separate local approval. Real archive ingestion
still requires acceptance. There is no operator import command here.

## Inputs and identity

Choose an instrument, a reviewed split revision, four ordered half-open
UTC periods and a common decimal price scale before reading observations.
Unassigned ticks and inexact conversions stop publication. Supply one entry
per source month in order. Use `Absence` for a surveyed missing month.
Excluding a confirmed vendor defect also needs its source digest, evidence
digest and an explicit approval reference from the trusted caller. The
publisher cannot grant that approval. An unresolved quarantine blocks work.
The importer retains its original frozen quality report and duplicate
positions. The handoff verifies both and rechecks the CSV and decoded row
digests. This detects drift within the trusted process. Independent checks
against source ZIPs remain necessary before real data acceptance.

The version is the lowercase SHA-256 of the exact canonical `manifest.json`
bytes. It binds the dataset kind, schema, split, price scale, ordered columns,
calendar and availability rules, importer and writer versions, month quality
reports, ZIP and CSV hashes, ordered decoded-row hashes and the partition
inventory. The catalog retains these bytes. Treat the full manifest and
coverage as privileged inspection data. A client may never infer future or
restricted information from them.

## Files and time

Each version under `Markets/<version>` has separate directories for
`development`, `validation`, `protected-1` and `protected-2` when populated.
Each directory holds only that period's files. Select by manifest bounds.
The suffix in `ticks-YYYYMM.parquet` identifies the source month. Each tick
keeps its raw time, declared precision, source hash, one-based row,
zero-based global sequence, exact sides, volume and duplicate flag.
Outside-session observations remain in ticks. Use the [replay cursor](market-time.md)
to order observations even if source time reverses.

`bars-YYYYMM.parquet` uses the month when the complete interval became
known. It can include a week that began in the previous source month.
Only closed, single-period intervals with observations are stored. Each
5m, 15m, 1H, 4H, 1D and 1W bar contains bid, ask and simultaneous
ask-minus-bid OHLC. Availability is the exclusive interval end at
sequence zero. Missing open time over five minutes marks partial coverage.
No synthetic fill is applied. Compute developing values and bounded quality
from authorized ticks at the requested cursor. A development reader may
receive only verified development files after authorization.

## Commit and recovery

Under the catalog lock the publisher writes to a unique directory in
`Staging`, flushes and reads back typed row groups, checks ordered rows,
hashes the files and verifies the exact inventory. It renames the stage on
the same volume, verifies the destination again and registers one row in
`market_versions` (schema step 4). Only a committed row makes a version
visible. The active diagnostic fixture and date-based exposure history
remain independent.

After interruption, leave incomplete stages and unregistered versions out
of all reads. Retry with identical inputs. A matching installed directory
is verified and reused, even after a lost commit acknowledgment. Stop and
investigate conflicting bytes. Never overwrite an existing version or infer
registration by listing directories. Use a [stopped backup](backup.md) on
the same build to recover the catalog and its files together.

## Verification

Run `pwsh -NoProfile -File .\tools\check.ps1 -Offline -Live` with the
disposable test prerequisites. See `tests/test_market_publication.py` for
the input fixture and independent Parquet checks. The live publication
tests interrupt registration on both sides of commit, retry, and restore
with the original runtime unavailable.
