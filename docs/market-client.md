# Market read clients

The [1.1.0 service contract](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/docs/market.md)
defines the optional `pythia.v1.MarketData` service. The [backend reader](market-reader.md)
advertises it for a launch with an explicit local approval.
The authenticated platform connection, runtime events and
diagnostics work independently of it.

## Inspect synthetic history

Use a disposable installation with a [local approval](market-reader.md) and
[published development data](market-publication.md). Do not infer approval
from the dates in an archive. When the feature is unavailable, check the
current launch and policy before troubleshooting the chart.

1. Open **Overview → Market Data**. The catalog lists each instrument,
   immutable version and permitted development range. **Refresh catalog**
   explicitly clears that window's selection and results. Choose the
   version again after refreshing.
2. Select **Inspect quality**, edit the UTC range and choose **Read report**.
   The initial selection covers at most the first 24 hours. Inspect up to
   24 hours at a time. Narrow busy slices further if needed. Counts apply
   only to the returned month slices. Missing data and approved exclusions
   are labeled separately. This price-free inspection may include findings
   later than a chart cursor and never supplies chart values or gaps.
3. Open **Markets**, select a pair and version, then enter UTC times as
   `YYYY-MM-DD HH:mm:ss` with optional fractional seconds (up to six digits).
   The start is inclusive. The end is exclusive. The backend checks the full
   intersecting intervals. Even a short range near a policy boundary can be
   refused for a weekly chart. Narrow the selection or choose a shorter clock.
4. Choose one interval or **All six** and press **Load snapshot**. One read
   supplies the window through the last microsecond inside the selection,
   including all ties there. A changed range, launch, version or interval
   clears previous points. A refused, expired or failed read has no preview
   and never substitutes another version. Retry explicitly.
5. Bid is the default. Choose Ask or Spread to show another server series
   from the same snapshot. The readout shows UTC bounds, status and exact
   open, high, low and close for the last or pointed candle. Amber marks a
   developing candle. Expand the gaps and closures below each chart for
   known ranges. Candles have no connecting lines. There are no invented
   quotes inside a gap. Each window keeps its own chart selection and zoom.
   Scroll over a chart to zoom. On longer series **Zoom in** focuses on the
   recent half and **Fit all** restores the full range.

The [selected chart library](chart-trial.md) loads locally with the logo
disabled. Find credit, a link and bundled notices under **Settings → About →
Third-party notices**. No external request is needed to view charts.

## Replay in Markets

Each Markets window has one position for its selected version. All six charts
use the same inclusive availability time and source sequence. This is a
session control. The desktop does not save it in a layout or user profile.

- **From start** reads the range start at sequence zero, including the first
  observation if it falls there. **Play** from a new selection does the same,
  then advances one eligible quote at a time, at most ten per second. A slow
  read slows playback. There is no catch-up queue.
- **Pause** stops that window at its last completed position. Leaving Markets
  also pauses it. Return and press **Play** to resume. The other window keeps
  its own position, side and zoom.
- **Step** becomes available after loading a position. It asks the service
  for the next eligible quote, including tied and duplicate rows in source
  order. The time may stay the same while the sequence changes.
- Type a UTC time inside the range and a decimal sequence from zero through
  `18446744073709551615`, then choose **Seek**. The maximum includes every
  tie at that instant. Editing pauses playback. **Cancel edit** returns to the
  displayed position. **Load snapshot** goes to the last included instant.
- An interval change requests the same position on the selected clocks.
  A version or range change starts a new selection. If the service reports
  that the next quote is unavailable, the range may be exhausted or the
  version may have gone away. The charts clear and the last position stays
  visible. Check the selection and seek explicitly or refresh the catalog.

See the [synthetic two-window rehearsal](market-replay-trial.md) for the
timing method and release handoff.

## CLI

Run against an already running backend. Each successful command prints
one ordered JSON array of complete pages. Replace the arguments with the
exact identifiers from the catalog and the approved range.

```text
pythia market catalog
pythia market quality PAIR VERSION POLICY START_US END_US
pythia market bars PAIR VERSION POLICY START_US END_US CURSOR_US SEQUENCE 5m
pythia market bars PAIR VERSION POLICY START_US END_US CURSOR_US SEQUENCE
```

Use decimal UTC microseconds for times and an unsigned decimal source
sequence. For desktop parity use the last microsecond before END_US and
sequence `18446744073709551615`. Omit the clock list for all six or supply
a comma-separated subset of `1W,1D,4H,1H,15m,5m`. Errors exit nonzero with
no partial output. Never copy local responses into issue reports.

## Native API

The [server access boundary](market-access.md) applies to both native
clients and direct callers on every page.

Call the asynchronous functions in `pythia_client::market` from the native
layer. Each accepts its generated request and returns the complete ordered
vector of its generated reply pages, or an error. The Python server bindings
are available in `pythia_api.v1.market_pb2` and `market_pb2_grpc`.

| Function | Request | Reply | WebView decoder |
| --- | --- | --- | --- |
| `list_datasets` | `ListDatasetsRequest` | `DatasetPage` | `parseCatalog` |
| `inspect_quality` | `InspectQualityRequest` | `QualityPage` | `parseQuality` |
| `read_bars` | `ReadBarsRequest` | `BarPage` | `parseBarRead` |

1. Read the existing health observation. Without `market_snapshot_v1`,
   leave Markets unavailable. The native client checks compatibility and
   capability on its authenticated channel before issuing a market RPC.
   An absent feature or gRPC `UNIMPLEMENTED` yields `market::Unsupported`.
   Treat it as local to Markets for that launch. Do not restart the backend,
   interrupt diagnostics or select an alternative version.
2. Give each independent read a fresh request ID, a limit of 1–256 and an
   empty initial continuation. Choose a catalog entry explicitly. Keep its
   immutable version, instrument and policy revision. Request inspection
   separately. Price-free month totals may include later findings and must
   never enter replay.
3. Send one bar query for the window with one to six distinct ordered clocks
   (`WEEK_1`, `DAY_1`, `HOUR_4`, `HOUR_1`, `MINUTE_15`, `MINUTE_5`).
   Use half-open UTC microsecond bounds and an inclusive pair of availability
   time and source sequence. Only an explicit `advanceOneQuote` can move that
   pair. Retry with the original ID and inputs, including the original cursor.
   Only the backend selects the next eligible quote, checks access, determines
   trading intervals and calculates prices.
4. Rust repeats the selection and launch on every page. It follows only the
   preceding reply's token. It checks exact echoes, policy and snapshot,
   ordered clocks, scale, coverage and effective cursor before returning.
   Tokens are opaque. The wire limit is 1 MiB per page. The client also caps
   a logical read at 256 pages and 16 MiB of encoded replies to bound buffering.
   Narrow the selection if the read is too large.
5. On a new seek, drop the old future and discard late results. On a stale
   snapshot discard all pages and start a new read with a fresh ID for the
   same explicit version. A denial returns no data or server detail.

## WebView boundary

Pass the original request and complete array of pages to the corresponding
decoder in `frontend/src/market.ts`. Only use the returned typed value after
the entire read passes. A malformed or mixed read throws. Do not append partial
pages to a visible chart. The desktop command checks the attached window
and observed launch before and after each logical read. Discard late results
on selection changes. The shared native observer owns runtime startup.

Every chart request includes a ticket with the current native subscription
ID and a strictly increasing order within that WebView. Rust drops a pending
read when a newer ticket, explicit cancellation or detach supersedes it.
The order survives a completed or cancelled read. A delayed invocation
cannot displace its replacement. The WebView also checks ticket identity
before publishing a complete result. Catalog and quality reads are separate.

Market values use camelCase keys, symbolic enum names and Base64 tokens,
matching the [published examples](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/fixtures/market-reads.json).
All 64-bit fields cross IPC as canonical decimal strings. Compare them with
`BigInt`. Preserve zero, including zero spread and sequence. Never convert
these values to a JavaScript number for comparison or transport. The decimal
scale is explicit. Only the chart renderer converts safe integer coordinates
to numbers. Unsafe values make the chart unavailable. Existing platform JSON
is unchanged.

## Verification

Run the [local checks](../README.md#local-build-and-verification). Package
verification materializes the synthetic examples in ignored
`contracts/fixtures/market-reads.json`. Python checks the released deterministic
wire digest, Rust exercises the binary and JSON codecs, and TypeScript checks
the same examples and malformed variants. The live suite runs the
`market_contract` test example against isolated authenticated TLS peers.
It checks a missing capability, an unimplemented method, a repeated step,
cross-page consistency, refusal and continued use of the workspace.
The [live client test](../tests/test_live_market_clients.py) publishes three
versions from two synthetic ZIPs. It exercises tied steps, playback, pause
on navigation, another window's zoom, and earlier chart labels after a
later price and gap change. It also checks CLI and direct RPC refusals with
the simulated backup target disconnected.
