# Reading market snapshots

The public backend serves the three [market RPCs](market-client.md) over the
same authenticated connection as health and diagnostics. It handles a
window's clocks together. It sends no chart requests to research workers.

## Launch and approval

The disposable fixture in `tests/test_live_market_reader.py` demonstrates
setup. It writes a separate `market_policy` object in the runtime's local
`Config/settings.json` before launch. Its fields are a reviewed `revision`
and four ordered half-open ranges named `development`, `validation`,
`first_protected` and `second_protected`. Each has signed UTC microsecond
fields `start_us` and `end_us`. One approval covers all four instruments.
Use a new revision for any change. Never infer authorization from the
published dates. Do not configure real archives with the synthetic fixture.
Use the separately [reviewed archive procedure](market-publication.md#reviewed-archives)
for surveyed files. Both dataset kinds use the same development-only gate.

A launch without a valid policy retains the existing diagnostic capability
only. A configured launch advertises `market_snapshot_v1`. Losing approval
blocks reads immediately. Restart after changing configuration to refresh
the advertised feature. Health and control remain independent of the
optional reader.

## Reading and replay

1. List the price-free catalog. Choose an explicit instrument, version and
   permitted range. A catalog snapshot freezes membership across pages.
   Newly [published versions](market-publication.md) appear in a fresh list.
2. Send one read with a fresh request ID, policy revision, range, clocks in
   display order, cursor and page limit. Follow opaque tokens with exactly
   the same inputs. Retry using the original request. Discard incomplete
   results on a stale token. Cancel the old RPC on a seek. Independent IDs
   may belong to different windows and never cancel one another.
3. The [access guard](market-access.md) covers full intersecting intervals
   before any file or cached price is selected. The backend checks local
   policy again after resolving the manifest and before delivery. Only
   eligible development files reach the reader. An authorized read never
   needs the independent disk or a permanent access entry.
4. A step chooses the earliest strictly later in-session position inside
   the selection. Keep outside-session rows for quality inspection only.
   A final bar must have reached both close and delivery. Until then,
   aggregate [visible ticks](market-time.md) including duplicate positions.
   The elapsed portion of a weekend is a scheduled closure. Missing open
   time over five minutes is a gap. A known exclusion is clipped to elapsed
   open time. Never use a future quote to finish a gap.
5. Inspect quality separately. A partially excluded month can contribute
   multiple ordered slices. Only the intersection with the requested
   interval is returned. Each approved exclusion has zero quote counts.
   Replay shows its elapsed open time as `APPROVED_EXCLUSION`. Time
   between individual excluded seconds stays subject to ordinary open-time
   and scheduled closure rules. Quality reports may include findings after
   the chart cursor. Never feed these totals
   into replay, scale or chart labels.

## Resource bounds

Three concurrent reads share the host. Excess demand returns
`RESOURCE_EXHAUSTED` without a queue. Deadlines and cancellation interrupt
read-only PostgreSQL lookups, including schema validation. File hashing and
batch decoding check cancellation as they progress.

- Each page has a 1 MiB limit and 1–256 entries per clock, counting bars
  and gaps together. Each logical read allows up to 256 pages.
- The launch keeps 16 catalog snapshots of at most 1,024 entries, 256
  read bindings and at most 32 cached results with a combined weight of
  32,768 rows including one unit per result. Cache eviction can require
  recomputation. An expired binding requires a fresh request ID.
- Each manifest is limited to 8 MiB. Price reads allow 373 days including
  full intersecting intervals and 16,384 rows across clocks. Inspection
  allows 512 month slices and 500,000 distinct instants per slice. Narrow
  oversized requests. Read batches contain at most 2,048 rows. These are
  initial synthetic workload limits, pending real archive profiling.

## Repeated catalog checks

Each chart or inspection page opens its own PostgreSQL connection on the
first permitted lookup and closes it on completion, failure or cancellation.
Autocommit gives each check a fresh view. Reuse within that page rechecks
the configured database, application role and schema. The reader still
checks approval and the catalog before fetching, when opening a view and
before delivery. Retry a failed read only after checking local approval,
the database and the requested version.

The backend retains up to eight immutable development projections per
launch. A projection with more than 2,048 file descriptors and coverage
segments combined is used without caching. Every lookup verifies the
current row identity and PostgreSQL's SHA-256 of the stored manifest.
Only a matching version, instrument, complete split and calendar can reuse
a projection. A miss also verifies the full binary manifest locally.
This cache retains no quotes, source reports, file handles or access grants.
Opening a partition still verifies its bytes on the same handle used to read it.

## Dense development histories

The reader verifies the same permitted files and applies the inclusive
time and sequence cutoff before reducing each bounded Arrow batch. In
each five-minute bucket it keeps the first and last eligible source rows,
every bid, ask and simultaneous spread extremum, and the exact count.
It also splits at the requested edges. This preserves partial-bucket gap
evidence and ensures that a future quote cannot affect the current view.
The six session clocks share the five-minute grid for modern New York
offsets. Pre-epoch timestamps use individual points.

Only developing bars and elapsed gap checks use this projection. Inspection
and single-step selection use the original rows. A step starts at the
cursor timestamp so later observations in that same second remain eligible.
No intermediate result survives the request outside the bounded snapshot
cache. See [projection equivalence tests](../tests/test_market_projection.py).

## Verification

Run the [locked local checks](../README.md#local-build-and-verification)
with `-Offline` and again with `-Offline -Live`. The live tests use
disposable PostgreSQL, a simulated unavailable backup location, a busy
worker, actual TLS calls, locked database tables and cancelled requests.

[Replay checks](../tests/test_live_replay.py) compare authenticated responses
for all six clocks with a [tick-by-tick reference](../tests/replay_reference.py).
It uses explicit UTC week openings and independent integer calculations.
Only the opaque snapshot ID comes from the response. The fixture checks that
changed future prices, gaps and duplicates cannot change an earlier view,
including around monthly boundaries, weekend closures and both DST changes.
It also delays final delivery, replaces a busy diagnostic worker after its
job finishes and retries two previous versions after cache eviction.
Desktop and CLI acceptance and the real archive comparison are separate.
