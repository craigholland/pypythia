# Runtime contracts for v1 clients

The [platform schema](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/proto/pythia_api/v1/platform.proto) adds three
independent capabilities to Health. Both GetHealth and SetGpu return the same
shape. Existing field numbers and the API major stay fixed. Hosts advertise a capability only once they implement it.
An older host omits these messages and can return UNIMPLEMENTED for a new RPC.

## Discovering workers and recovery

When `worker_catalog` is absent, use legacy recovery fields and built-in
controls. Legacy provider features alone cannot establish device requirements
for new submissions. Keep exact saved receipts accessible. With a catalog, use
`types` as the complete set, including registered but unavailable types. Each
entry has a unique nonblank `requirements.worker_type`. This key is stable
across process replacement. Labels may change. An owner enum describes the
execution boundary. It grants no authority and carries no receipt-owner identity.

Requirements express CPU and GPU slot counts and memory and VRAM in MiB.
`accepts_input_ref` describes opaque provider input support. Offer new work
only for a known owner, supported requirements, current availability and a
compatible authenticated session. Account for database readiness, provider
readiness and GPU intent. The server checks all permissions independently.

A recovering entry has a reason and retry delay in seconds. Zero means a
replacement is awaiting readiness. A remaining sibling can still provide
capacity. Use the entry's `available` flag. Missing recovery means no active
incident. Never merge the catalog with field 14, even when the catalog or the
set of recovering entries is empty.

### Compatibility with 0.2.1

The legacy decoder rejects an entire reply when field 14 contains even one
unrecognized key. Keep the original projection for supported built-ins.
Catalog hosts keep newly registered provider keys out of **both** the legacy
recovery list and legacy action features. Do not alias arbitrary types to old
provider names. Preserve the diagnostic feature. Project actual CPU PIDs,
GPU readiness and intent, provider readiness and reduced capacity truthfully.
A legacy action cannot be advertised for an unavailable type.

The [mixed example](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/fixtures/health-mixed.json) is a synthetic
Health reply shared by Python, Rust and desktop tests. One CPU sibling can
serve work and one unfamiliar type is cooling down. The old decoder still
offers the working CPU and GPU. The new reader reports both incidents.
With a catalog, the current controls offer eligible built-in and provider
workers using their configured labels. Only the fallback for a host without
a catalog limits new choices to built-ins. A contradictory entry cannot
enable a check. Receipt lookup stays independent of dispatch eligibility.

To repeat the compatibility check after the reader evolves, use a full clone
and read both `contracts/proto/pythia_api/v1/platform.proto` and
`frontend/src/health.ts` with `git show <commit>:<path>` at the released
0.2.1 commit `ab4cdebd6c3c128cf32c3bcc7b26e4bf232430d6`. Decode the current
GetHealth and SetGpu fixture bytes using that descriptor in a separate pool.
Include default scalar and repeated values and keep snake_case names. Add
`state: "running"` and run the released `parseSnapshot` and `executors`
against the cases in `frontend/src/runtime-contract.test.ts`, including the
invalid field-14 control. This comparison needs no running host.

## Resource samples

Each present scope has its own UTC observation time in Unix milliseconds.
Samples can have different ages. Reject replies for stale launches and show
stale samples as such. An absent scope or counter means unavailable. A present
zero is a measurement. Utilization is finite and in the range 0–100.

| Scope | Utilization | Used and limit in bytes |
|---|---|---|
| machine | Total CPU across logical processors | Physical RAM used and total |
| job | Backend Job Object CPU normalized to the same machine capacity | Job committed memory and configured job limit |
| gpu | Whole configured device | Device memory in use and total device memory |

The backend starts independent sampling loops per launch. Each waits one
second after its last read. Health requests copy the latest observations
without waiting for counters, calling workers or consulting event history.
The first CPU reading establishes a baseline. A failed probe keeps the last
good observation with its original time. Treat a sample older than three
seconds at receipt as stale. A scope without a reading stays absent.
Never reuse observations across launches. The native clients check launch
identity again after receiving health.

- Machine CPU uses changes in busy user and system time divided by the
  change in total time across logical processors. RAM is total physical
  memory minus available memory.
- Job CPU uses cumulative user and kernel time divided by elapsed time
  times the logical processor count. Windows reports current job commit
  separately from peak commit. The limit is the hard cap verified at startup.
- A configured GPU worker type enables an optional read of the system
  NVIDIA driver via NVML. Report the whole device only on single-device
  systems with default visibility or device 0. Other mappings and unsupported
  counters stay unavailable. Utilization covers the driver's own sampling
  window. Memory uses NVML v2 allocated bytes, which exclude the separate
  driver reservation. No CUDA context or worker is started for observation.

For a Windows comparison use 30 one-second observations at idle and another
30 under a steady synthetic load. Match scope and cadence in Task Manager.
Record the mean percentage point differences for machine CPU and RAM
(targets 5 and 2 respectively). Also compare Windows total processor time
and available bytes. Processor utility can differ from busy time with clock
speed changes. Check the job's CPU deltas, current committed bytes and exact
limit through Windows job queries. Release any test handles before stopping
the backend. Compare device utilization and memory with `nvidia-smi`, allowing
for sampling skew and whole MiB rounding.

The native JSON contract encodes the new 64-bit times, byte counts and sequence
numbers as canonical decimal strings. No rounding through JavaScript numbers.
Missing optional readings become null. Protobuf retains integer values.
Unknown enum numbers round-trip in native bindings. Display unknown events
generically and never infer a permitted action from an unknown owner or kind.

## Event delivery

The presence of `event_feed` advertises GetRuntimeEvents. With no field or
an UNIMPLEMENTED reply, report unsupported history and retain the cursor.
`available` reflects the latest journal I/O in this backend. Health never
opens SQLite. Retry reads with backoff even after a failed observation.
A failed read reports UNAVAILABLE and marks history incomplete until a
successful observation. A known writer gap stays visible independently. Surface `history_incomplete` even if the
journal is unreachable. A client may still observe independent read-only
status. Never start or repair the runtime to satisfy an event read.

Authenticate with the existing platform credentials over loopback TLS and
bind `x-pythia-launch` to the current verified launch. Reject a stale launch.
The RPC reads only. It neither acknowledges events nor changes the journal.

1. Request 1–256 events. Omit `after` for the oldest retained entry. An
   explicit cursor has a generation of 32 lowercase hexadecimal characters
   and an exclusive uint64 sequence. Zero precedes the first entry.
   Malformed requests return INVALID_ARGUMENT. A sequence ahead of the
   current generation’s high-water mark returns OUT_OF_RANGE.
2. Return events in increasing sequence order within `next.generation`.
   Use journal order even when timestamps tie. `next.sequence` is the last
   returned sequence. On an empty page keep the valid input position or the
   current retained floor for a new or rebased cursor. The floor immediately precedes the
   oldest retained row, or equals the high-water mark when empty. Never return `has_more` without progress.
3. On expiry return GAP_EXPIRED and resume at the greater of the supplied
   sequence and the floor. Out-of-order observations can expire inside a
   page. Retain earlier survivors and warn on cursors before that hole. On journal
   replacement return GAP_REPLACED and rebase to the new generation before
   comparing sequence numbers. Signal a known discontinuity with GAP_INCOMPLETE
   or a history-gap event. Keep the independent incomplete flag visible if
   several conditions coincide. A normal lifecycle reset keeps the generation.
4. Persist accepted events and the new cursor together. On partial delivery,
   malformed pages or failed persistence, retry the previous cursor. Deduplicate
   by `event_id`. Drain `has_more` pages before waiting to poll again. Keep
   per-profile read state separate. Never advance past an unknown gap reason
   without reporting incomplete history.

### Native client and CLI

`pythia_client::events::read(limit, after)` returns a validated batch.
`pythia events [LIMIT [GENERATION SEQUENCE]]` prints one batch with
`events`, `next`, `has_more`, numeric `gap` and `history_incomplete`.
The default limit is 64. See the [page fixture](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/fixtures/runtime-events.json)
for two equal-time observations above the JavaScript safe integer range.

| Gap | Consumer action |
|---|---|
| 0 | Continue in journal order. Check the independent warning. |
| 1 | Report expired entries and accept retained survivors. |
| 2 | Report replacement and use the new generation, even for a lower sequence. |
| 3 | Warn about incomplete history and accept valid observations. |

A missing backend, failed authentication, changed launch, cursor ahead of
history, malformed page or unknown gap returns an error without a cursor.
Check `status` for an independent warning or confirmation. A read never
repairs a stale lock or dispatches work. The native client validates the
launch again after receiving the page. Only native code handles runtime
paths, credentials and TLS. The read-only library and CLI leave persistence to
the caller. The [desktop consumer](desktop-profile.md#notification-delivery)
commits each received page with its cursor and tracks read IDs separately.

### Confirming an offline transition

The supervisor assigns one stable ID per confirmed transition. A second loss in
the same launch gets a different ID. Native read-only status exposes the same
`event_id`, `occurred_at_unix_ms`, `launch` and `kind` as the eventual event for
a confirmed stop or failure. The launch can be empty for a repair without a
live launch. Never treat a timeout as proof of shutdown. Display the confirmed
transition immediately, then reconcile by ID after restart. The offline
observation cannot advance the journal cursor.

Use a 32-character lowercase hex event ID, a UTC Unix millisecond timestamp,
a bounded component code (supervisor, backend, worker, provider or journal),
a severity and a transition kind. Context is limited to an optional stable
worker key and a machine-readable reason code, each at most 128 UTF-8 bytes.
Omit arbitrary text, paths, command lines, payloads, tokens and exception
details. Routine samples and unchanged status create no events.
