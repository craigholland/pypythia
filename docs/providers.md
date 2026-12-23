# Provider launch and authenticated diagnostics

The provider declares the workers it needs and can request a synthetic
diagnostic. The backend owns scheduling, worker processes and the receipt
ledger. Leave `ENABLE_PYTHIA_CORE=false` for a standalone installation.

## Prepare an installation

1. Pin the same [verified contract wheel](../README.md#shared-contract-package)
   in each independent Python environment. Install the `grpc` extra for the provider.
   Workers can use `pythia_api.v1.worker_pb2` with the base package alone.
   Other implementations can generate from the [released v1 schemas](https://github.com/craigholland/pypythia-grpc/tree/1493f3543ddb2a341a151f4e0e86f2fa0c851833/contracts/proto/pythia_api/v1).
2. Have the operator apply the [provider and worker settings](workers.md#configure-a-host).
   The backend reads a stable identity, command, working directory and worker
   specifications at startup. A provider cannot register itself.
3. Enable `ENABLE_PYTHIA_CORE=true` for the host and both clients. Start the
   backend. Missing installations or incompatible declarations reject startup.

The host passes only Windows environment essentials (`SYSTEMROOT`, `WINDIR`,
`TEMP`, `TMP`, `PATH` when present). The child reads **one binary
`ProviderLaunch` protobuf to EOF on stdin**, without a length prefix. Check
`contract_major == 1`. Keep every field confidential. Never print the launch
message or persist its secrets. No host Python package, runtime directory,
settings file or credential filename is part of this interface.

## Authenticate each direction

All endpoints use TLS on `127.0.0.1`. The provider listens on `provider_port`
using its own `provider_key` and `provider_certificate` PEMs. It connects to
`backend_port` with `backend_certificate` as its trust root. Each new provider
process receives fresh credentials. Both directions use exactly one of each
metadata field, `authorization` (the raw token), `x-pythia-launch` and
`x-pythia-instance` (the matching launch and instance strings).

| Caller | RPC | Required authorization |
| --- | --- | --- |
| Backend | `Provider.GetCapabilities(Empty)` | Provider verifies `capability_token` and both identities before replying. |
| Provider | `ProviderGateway.SubmitDiagnostic(ProviderSubmission)` | Backend verifies `submission_token`, both identities and the live session. New work also needs the negotiated worker type. |
| Desktop or CLI | `Platform` health and mutations | Separate client credential. Mutations also require the current launch from health. |

Reject missing, duplicate, stale or wrong-direction credentials. Use a
constant-time token comparison. A client cannot call the gateway and neither
provider credential authorizes a client operation. These checks separate RPC
roles within a trusted local installation. Code running under the same Windows
account remains inside the workstation trust boundary.

## Negotiate before submitting

The backend initiates `GetCapabilities`. Return `Capabilities` with major 1,
the received launch and instance, and the configured provider types once each
in `features` and `workers`. Keys and all four resource values must match
the trusted configuration exactly. Each `WorkerRequirement` declares one CPU slot and
a positive `memory_mib` within the job limit. CPU declares zero GPU slots
and zero VRAM. GPU declares one GPU slot and positive `vram_mib`. Declarations
are compatibility checks. They do not reserve memory or guarantee GPU capacity.

Return the handshake promptly. The backend allows four seconds and cannot
accept callbacks during initial negotiation. Submit separately after returning.
Transient unavailability during startup can be retried with the same request.
The three-attempt recovery budget resets after 60 continuous seconds starting
at successful authenticated negotiation. A new process gets a new instance and
tokens even if the backend launch stays the same. See [recovery](../README.md#recovery-and-compatibility).

## Submit and retry

Save a canonical UUID string (`submission_id`), dataset SHA-256 (`dataset`),
negotiated `worker_type` and an opaque `input_ref` of 1–256 bytes before
submitting. The launch message includes the active dataset digest. The host
supplies the verified dataset location and forwards the reference unchanged
to a worker with the `input-ref` capability. Only the provider and its worker
interpret this reference. The API accepts no executable or path override.

The gateway returns a committed `Receipt` with the original UUID, row count,
checksum and worker PID. Retry an interrupted call with the identical saved
inputs and the current session credentials. The PID on replay is historical.
Changing any input under that UUID causes a conflict. A committed receipt can
be replayed after a dataset switch. New work requires the active dataset and
an available worker. Client requests have no reference and cannot reuse a
provider receipt.

Concurrent identical submissions share the committed result. A different
`input_ref`, worker type or dataset under the same UUID is a conflict, even
during execution. A new UUID needing an occupied worker type receives
`UNAVAILABLE` if none is free. Retry the saved request when capacity returns.

## Identity, upgrade and rollback

The operator identity stays inside the host. Each negotiation produces a new
grant bound to that identity. PostgreSQL stores the caller scope and provider
identity with the immutable submission. Desktop and CLI share the desktop
scope, even when using a provider worker. An authenticated provider may
resubmit its exact committed request under a new grant after a type is
retired. Keep the old key and reference bytes. A different provider or scope
cannot receive the receipt. A revoked session cannot receive a result, even
when another caller finishes the same work. A miss needs current dispatch
rights. A read-only desktop lookup never dispatches.

1. Stop the backend and take a consistent backup of the database and matching
   runtime settings, requests, credentials and dataset versions. Keep the old
   software and provider configuration with the backup. Do not copy a running
   PostgreSQL data directory.
2. Use the [side-by-side procedure](migrations.md) for a disposable
   0.3.0 installation. For later compatible changes, stop the backend,
   leave PostgreSQL running and run `python -m backend.database upgrade`.
   Previously empty references identify desktop requests under the old v1
   contract. Older nonempty references have no verified owner. Upgrade retains
   them as `unverified` and denies access. Never assign them to the current
   installation. Any later migration needs independent evidence linking each
   original submission to a stable owner and explicit operator approval.
3. Replace the previous worker command map and service environment settings
   with [the current configuration](workers.md#configure-a-host). Preserve
   the identity through upgrades and worker renames. Test with disposable
   synthetic requests before resuming work.
4. Roll back only a staged copy before switching. From cutover onward,
   preserve both installations and follow the
   [recovery procedure](migrations.md#recovery-boundary) to reconcile
   any later receipts before resuming work.

## Verify locally

Run the [live checks](../README.md#live-tests-and-optional-acceleration).
The isolated [synthetic service](../tests/fixtures/sample_service/provider.py)
uses only generated bindings, gRPC and the standard library. Its test harness
uses disposable files to trigger requests and observe responses. Those files
are specific to the fixture. The tests verify real RPC direction checks,
worker dispatch, committed replay, provider loss and the optional CUDA path.
