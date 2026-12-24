# Market read clients

The [1.1.0 service contract](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/docs/market.md)
defines the optional `pythia.v1.MarketData` service. This checkout supplies
bindings and client validation. Its backend does not advertise or implement
the service yet. The authenticated platform connection, runtime events and
diagnostics work independently of it. The six chart positions remain
placeholders and the workspace can still remember the selected timeframe.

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
pages to a visible chart. The desktop does not issue chart reads in this build.

Market values use camelCase keys, symbolic enum names and Base64 tokens,
matching the [published examples](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/fixtures/market-reads.json).
All 64-bit fields cross IPC as canonical decimal strings. Compare them with
`BigInt`. Preserve zero, including zero spread and sequence. Never convert
these values to a JavaScript number for comparison or transport. The decimal
scale is explicit. Existing platform JSON is unchanged.

## Verification

Run the [local checks](../README.md#local-build-and-verification). Package
verification materializes the synthetic examples in ignored
`contracts/fixtures/market-reads.json`. Python checks the released deterministic
wire digest, Rust exercises the binary and JSON codecs, and TypeScript checks
the same examples and malformed variants. The live suite runs the
`market_contract` test example against isolated authenticated TLS peers.
It checks a missing capability, an unimplemented method, a repeated step,
cross-page consistency, refusal and continued use of the workspace.
