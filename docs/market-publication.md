# Publishing a market version

The internal `backend.market_publication.publish` operation accepts a
`Publication`, a pinned FX calendar and a stream of [validated months](histdata.md).
Use this path only for synthetic fixtures. It writes `synthetic-fx`.
The [backend reader](market-reader.md) resolves registered versions under
a separate local approval. No client can start an import.

## Reviewed archives

The operator entry point is `backend.market_archive.publish_archive`.
It writes `histdata-fx` with the same partition and cursor rules. Complete
the [archive entry checks](https://github.com/craigholland/pypythia/issues/91)
before using real data. Use a clean, initialized verification root with the
optional provider disabled. Select the four approved periods independently
in the local market policy. Publication checks the configured revision and
periods before conversion and again before handing off for registration.

The operator path automatically applies the [New York development clock](market-time.md#source-and-replay-clocks)
to the reviewed source inventory. Check the ZIP digests against the clock
review before scheduling. A replacement source needs a new review. Each
worker uses the approved split and the locked zone. The coordinator resolves
each source month boundary separately, including missing months. Coverage,
gaps and bar completeness use elapsed UTC time. The version binds the split,
source digests, clock rule and IANA revision even when all ticks are in winter.
Rebuild to obtain a new version. Leave previous versions intact.

From a trusted local script with a Windows main guard, pass the publication
plan, a chronological list of source months and `workers` (default one).
Reconcile the entire inventory with the source directory before and after
each run. Include every expected month, including leading missing months.
Keep paths, approvals, evidence and both clean copies outside Git.

- In a trusted operator inventory arranged as `histdata/PAIR/`, the
  publisher checks the sibling `histdata/patch/price-review.csv`
  automatically when the patch directory exists. Keep this directory
  under operator control. For any layout, supply
  `publish_archive(plan, sources, patch_dir=review_directory)` to require
  a specific ledger. An explicit directory or an existing patch directory
  with a missing or unreadable ledger blocks publication. Inventory
  roots without a patch directory retain their previous behavior.
- For a [reviewed change of column order](histdata.md#reviewed-column-order),
  keep the optional `side-order-review.csv` in that same directory.
  A layout decision applies to one complete development ZIP. It cannot
  approve a replacement price, a move between periods or a source exclusion.
  Without a decision, a mixed-order file still blocks publication.
- Use [interior exclusions](histdata.md#approved-interior-exclusions) only
  for individually approved development ranges. Supply the unmodified
  `SurveyedMonth` with its full physical count. A missing month or
  whole-file exclusion cannot carry a range decision.
- All [review decisions](histdata.md#reviewed-corrections) are snapshotted
  before scheduling. Each worker receives only the applicable approvals.
  The coordinator rechecks them after building the version. An approval
  cannot accompany a missing or excluded month. Keep ledger copies
  outside the published version. Only applied decision hashes and
  price-free metadata enter the manifest. A changed approval creates
  a new version. Unrelated or unresolved entries leave its bytes unchanged.
- Use `SurveyedMonth(month, path, sha256, rows)` with the absolute original
  ZIP path, survey digest and expected row count. Pass `Absence(month)`
  only for an independently verified missing file.
- For an approved source defect, supply the original surveyed file with
  its `exclusion` set to an `Absence` carrying the confirmed quarantine,
  approval reference and evidence digest. The publisher reopens the file
  and requires the same digest, source row count, reason and witness row.
  The manifest keeps the rejected row count separate from imported rows.
  A different finding,
  an unexpected success or an importer error stops publication.
- Use up to 24 processes within the machine's memory budget. Each holds
  one source month and its chronological index. The coordinator reserves
  sequence numbers from the inventory, checks the returned counts and
  combines monthly bar contributions in order. Only the coordinator writes
  finished bars and registers a version. The 8 MiB catalog limit applies
  before registration.

Repeat with an empty root and the same inputs. Compare both manifests,
partition hashes, decoded row hashes, coverage and the local survey.
Investigate any difference before acceptance. No access to validation
or protected observations is granted by a successful publication.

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

For a partially retained month, `quality.exclusion` binds the original
row count, inclusive range, raw endpoints, UTC label intervals, reason,
approval status, decision digest and evidence digest. The decision digest
uses the same canonical JSON encoding as row reviews, including the private
approval reference. The range length plus retained rows must equal the
survey count. The manifest row total counts published ticks. Physical
row numbers and sequence values can jump over a recorded exclusion.
No tick or bar contribution is written for excluded rows.
The minute block keeps its original `start_us` and `end_us` fields.
Isolated seconds use `intervals`, an ordered array of two half-open
UTC microsecond pairs. Only the individual intervals mark intersecting
bars partial. Apply ordinary missing-time rules between them.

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
with the original runtime unavailable. The generated archives in
`tests/test_market_archive.py` check identical serial and parallel output,
the original streaming publisher, quarantine handling and an authenticated
read after a registration retry.
