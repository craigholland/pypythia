# Dedicated Windows workers

The backend launches each worker directly and owns both ends of the conversation.
The CLI and desktop continue to use the platform API. A diagnostic selects a
registered executor by name. No submission can choose a command, arguments,
environment or dataset path.

## Configure a host

With `ENABLE_PYTHIA_CORE=false` (the default), no provider installation is
needed. The backend starts one to four `cpu` workers using its own Python.
For the optional `gpu` worker, set `PYPYTHIA_GPU_PYTHON` to an absolute path
as described in the [README](../README.md#live-tests-and-optional-acceleration).
Both run `-B -m backend.worker` followed by their type.

To use the existing optional provider, stop the backend. Set
`ENABLE_PYTHIA_CORE=true`, `PYPYTHIA_PROVIDER_PYTHON` and
`PYPYTHIA_PROVIDER_ROOT` for its capability service. Install a separate v1
diagnostic worker. Add a `worker_commands` object to the runtime's
`Config/settings.json`. Substitute the actual executable and installed module
for this example.

```json
{
  "worker_commands": {
    "extension": ["C:\\Workers\\env\\Scripts\\python.exe", "-I", "-m", "example_worker"]
  }
}
```

Each entry is an argument array starting with an absolute path to a local
trusted `.exe`. The backend launches it without a shell from the public
checkout root. Install dependencies into the selected environment. Workers
receive neither the provider import path nor its installation variables.
The working directory, host modules and runtime files are not worker APIs.
These are trusted local programs running as the same Windows user. Job Objects
manage resources and lifetime, and do not isolate secrets.

The provider must advertise `extension`. Its CPU worker starts at launch.
Use `diagnose sample-ext extension` with a new request name. For an optional
`extension-gpu` entry, install a distinct GPU command. `gpu-on` starts it
alongside the built-in GPU worker and `gpu-off` retires both. Dispatch also
requires the provider to advertise the requested type. The CPU path never
requires CUDA. A failed handshake rejects startup or the GPU toggle. Inspect
`backend.log` and the worker start and loss events in the backend JSONL log.

Keep the provider disabled until both a compatible service and worker
are installed. See [provider launch and submission](providers.md) for the
generated interfaces and credential scopes.

## Worker protocol v1

[worker.proto](../contracts/proto/pythia_api/v1/worker.proto) is the wire
contract. Generate `pythia_api.v1.worker_pb2` with `tools/generate.py` or use
the schema with your own protobuf toolchain. Use binary stdin for `Command`
and binary stdout for `Reply`. Write a four-byte unsigned little-endian
length followed by exactly that many protobuf bytes (1–65,536). Flush every
frame. Send logging to stderr only.

Each command carries an `Identity`. Echo the entire identity in each response
and include the actual worker PID, which can differ from a venv launcher's PID.
The backend checks PID membership in that worker's nested Windows Job Object. Major 1,
worker type, random process instance and dataset SHA-256 stay fixed. The
backend issues a fresh random exchange ID for every command, even when
retrying the same submission. Never send unsolicited frames.

| Command | Worker response | Deadline |
| --- | --- | --- |
| `initialize` (first and only once) | Verify major, type and the bytes at the absolute read-only Parquet location against the dataset digest. Return `ready` with the `diagnostic` capability. | 20 seconds |
| `heartbeat` (idle probe after five seconds) | Echo `heartbeat`. | 3 seconds |
| `diagnostic` | Echo the saved submission UUID in `result` with positive row count and nonnegative checksum, both fitting signed 64-bit storage. While computing, send a `heartbeat` on this exchange every second. | At most 3 seconds of silence and 10 seconds total |
| `shutdown` | Echo `shutdown`, flush and exit. | 1 second for the reply, then 1 second to exit |

Provider workers must also advertise `input-ref` in `ready`. A provider
diagnostic carries 1–256 opaque bytes in `Diagnostic.input_ref`. The worker
interprets them. CLI and desktop requests use an empty field. Built-in workers
reject nonempty references. The existing field numbers remain unchanged.

Reject an incompatible major or invalid command by exiting. The host treats
EOF, malformed frames, identity mismatches, unexpected outcomes and missing
heartbeats as failures. Checkpointing and cancellation are reserved for
future research-engine work. Neither has a v1 command.

## Ownership and cleanup

- Select an idle worker of the exact type. Its nonblocking lock reserves the
  entire exchange, including progress and response validation. Only its I/O
  thread touches the pipes. Probes skip busy workers.
- Release on a matching result. On failure, mark the worker retiring before
  releasing the lock. An interrupted submission returns an error and the
  client can retry its saved request. The host looks up the committed receipt
  before validating the active dataset for new work. It closes that connection
  before dispatch. Computation and duplicate waits hold no host lock.
- Matching retries share a pending result until commit or failure. Each caller
  can time out independently. A different ID gets `UNAVAILABLE` if no worker
  of the required type can be reserved. The host never queues that request.
  A short final transaction inserts one receipt or compares all immutable
  inputs with the existing row and returns that row on an exact match.
- Reconciliation removes the retiring worker, ends its subtree and closes
  its pipes before creating a replacement with a new instance and new pipes.
  GPU release and shutdown remove workers from selection before draining an
  active exchange. A failed pipe is never reused. Replacement startup runs
  outside the inventory lock. A release or stop cancels an unfinished
  handshake and closes a replacement that became ready during cancellation.
- Health reports the currently registered worker PIDs. During replacement a
  running backend can briefly report fewer workers, including zero. Wait for
  a new PID and the expected count before relying on restored capacity.
  The additive v1 fields `worker_recovery` and `gpu_enabled` distinguish
  [per-type recovery](../README.md#recovery-and-compatibility) from provider
  connectivity and explicit GPU release. Regenerate both clients with the
  standard local build after updating the schema.
- Every worker inherits the backend's memory-limited Windows Job Object.
  Before resuming the suspended executable, the backend also puts it in a
  nested kill-on-close job. That lets the host retire a single launcher and
  its descendants even if the launcher exits first. Graceful shutdown drains
  work and requests exit. Forced backend exit releases the job handles.

## Reproduce

Run the [local checks](../README.md#local-build-and-verification) and repeat
with `-Live`. The ordinary suite exercises framing, field compatibility,
reservation, timeouts and stale replies on real pipes. The live suite creates
a disposable provider and an isolated worker from cached CPU dependencies.
Its test-only checksum module adds 17 to the built-in sum. The test checks
the launcher and interpreter images, specific job membership, the 6 GiB
limit, recovery after forced exit and graceful cleanup. Add `-Live -Gpu`
for actual built-in CUDA coverage. No external provider is required.
