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

Stop the backend before editing the protected `Config/settings.json`.
Add this `provider` section alongside the existing roots and port settings.
Replace all example values with your approved installation. Choose a unique,
stable identity for this provider. Never reuse it for a different provider.

```json
{
  "provider": {
    "identity": "example-lab",
    "command": ["C:\\Service\\service.exe", "--serve"],
    "working_directory": "C:\\Service",
    "workers": [
      {
        "worker_type": "sample-batch",
        "label": "Batch CPU",
        "command": ["C:\\Workers\\batch.exe", "--worker"],
        "cpu_slots": 1,
        "memory_mib": 256,
        "gpu_slots": 0,
        "vram_mib": 0,
        "accepts_input_ref": true
      }
    ]
  }
}
```

Use case-sensitive identities and keys of 1–128 ASCII letters, digits,
underscores, dots or hyphens. Start with a letter, digit or underscore.
Supply a printable label of 1–128 characters. Keys must be unique. The
built-in `cpu` and `gpu` keys are reserved even without a GPU installation.
Both commands require an absolute existing .exe and at least one nonblank
argument. The service runs in its existing absolute directory. Workers run
in the checkout root. Install their dependencies in their own environments.
Commands run without a shell. The backend starts each child suspended,
assigns its nested Job Object, then resumes it. All programs run as the
same Windows user. Job Objects control resources and lifetime.

Set `ENABLE_PYTHIA_CORE=true` for the host and both clients after installation.
Startup rejects missing commands, invalid directories, duplicate keys, invalid
resource values or a declaration that differs from the operator settings.
Repair the configuration before resetting a failed launch. CPU types start
at launch. A GPU type requires one GPU slot and positive VRAM in MiB.
`gpu-on` starts configured GPU types together. `gpu-off` drains them all.
Each type retains its own replacement budget. Built-in diagnostic declarations
use one CPU slot and 256 MiB, plus one GPU slot and 512 MiB VRAM for the GPU.
These describe requirements, not measurements or memory reservations.

Inspect `status` for `worker_catalog.types` and use the exact
`requirements.worker_type` for `diagnose NAME WORKER_KEY`. Choose a new
request name for new work. Only an authenticated provider can supply opaque
references. A worker with `accepts_input_ref` false can still serve desktop
diagnostics.

Keep the provider disabled until both a compatible service and worker
are installed. See [provider launch and submission](providers.md) for the
generated interfaces and credential scopes.

## Worker protocol v1

[worker.proto](https://github.com/craigholland/pypythia-grpc/blob/833f6d3c927588ddff0ade8a2f3ba8940ec114d1/contracts/proto/pythia_api/v1/worker.proto) is the wire
contract. Use `pythia_api.v1.worker_pb2` from the
[verified wheel](../README.md#shared-contract-package) or use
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

Workers configured to accept references must also advertise `input-ref` in `ready`. A provider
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
