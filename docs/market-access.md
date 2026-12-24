# Development-only market reads

The local approval covers one chronological split across the four pairs.
Each period has an inclusive start and exclusive end in UTC microseconds.
The two protected periods retain distinct identities. Treat gaps as unknown.
Never derive an approval from observed file dates, the current dataset or
the availability of the independent history disk.

## Backend integration

Create one `MarketAccess` per authenticated caller and launch. Use the
locked FX calendar, local approved policy, immutable catalog projection,
the existing [exposure service](exposure.md), a UTC microsecond clock and
the local `exposure.observed_us` lookup for stable refusal timestamps.
The policy and catalog callbacks must be local, price-free and independent
of both evidence writers. The projection must identify the exact version,
instrument, development period, revision, calendar and availability rule.

Use `guarded_page` for both bar and inspection RPCs. It checks credentials
and launch before parsing the request. Never resolve a version, consult a
continuation, inspect a cache, search for a quote or open a file first.

- The shared split must cover the request, step search, inclusive cursor
  and full intersecting calendar bars. A week crossing a boundary is
  forbidden even if the publisher omitted that bar. The requested range
  supplies the scale inputs. Declare any additional backend warm-up or
  scale ranges via the server-only `supporting_ranges` callback to
  `guarded_page`. This pure calculation populates `Selection.support`
  before authorization without consulting a file or cache.
- Fetch only through the supplied permit. Use `development_file` with the
  corresponding trusted catalog file record. It derives a direct path under
  `Markets/<version>/development`, rejects aliases and checks the bytes on
  the same handle. Do not load a complete multi-period manifest into a
  chart reader. Filter eligible rows and compute scale and replay metadata
  at the effective cursor. Whole-month inspection summaries stay separate.
- Preserve the permit and page index in cache keys. The guard retains
  bindings for up to 256 reads and 256 pages per read. A step must retain
  one effective cursor. A stale continuation requires a new logical read.
  The guard rechecks policy and catalog before releasing each result.
- An authorized read never records permanent evidence. A refusal has a
  stable event identity across retries. Its local write can fail or wait
  without granting access or holding the read registry lock. Let the
  background reconciler mirror pending refusals.

If someone sees protected information manually, stop the inspection and
report the instrument, affected UTC bounds, dataset and split privately to
the Owner. Treat every potentially affected date as opened immediately.
Record a manual or uncertain opening under the [permanent history
procedure](exposure.md). Preserve the same ID and observation on retry.
Do not disclose anything in response to an unconfirmed opening. The chart
gate never grants a protected read, even after a confirmed opening.

## Verification and remaining integration

Run the locked checks and the live suite. The isolated TLS test exercises
the common native client and direct RPC retries against the guard, including
durable refusal deduplication. Unit tests cover physical separation,
cold and cached reads, continuation conflicts, independent windows and
a stalled or failed evidence writer.

The shipped application still leaves the optional market service unavailable.
Wire this guard into the bounded reader and catalog before advertising
`market_snapshot_v1`. Repeat through the actual desktop and CLI when their
Markets commands are connected. Those end-to-end checks remain prerequisites
for importing any real archive.
