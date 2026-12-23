"""Issue a fresh pair of directional credentials for one provider process."""

import os
import secrets
import threading
from dataclasses import dataclass

import grpc

from backend.adapters.loopback import tls_identity
from backend.adapters.paths import credential
from backend.adapters.rpc import MAJOR, channel
from backend.adapters.runtime import read
from backend.domain.capacity import WorkerType
from backend.domain.diagnostic import Grant
from pythia_api.v1 import launch_pb2 as launch
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


@dataclass(frozen=True, repr=False)
class Session:
    """Inbound authentication material for exactly one negotiated provider process."""

    launch: str
    instance: str
    token: str
    grant: Grant

    @property
    def features(self) -> tuple[str, ...]:
        """Return worker types authorized for this authenticated instance."""
        return self.grant.features


def bootstrap(dataset: str) -> launch.ProviderLaunch:
    """Issue fresh TLS material, instance identity and separate tokens for both RPC directions."""
    settings = read("settings.json")
    key, cert = tls_identity()
    return launch.ProviderLaunch(
        contract_major=MAJOR,
        launch=os.environ["PYPYTHIA_LAUNCH"],
        instance=secrets.token_hex(16),
        dataset=dataset,
        backend_port=settings["port"],
        provider_port=settings["extport"],
        backend_certificate=credential("tls.pem").read_bytes(),
        provider_certificate=cert,
        provider_key=key,
        capability_token=secrets.token_hex(32),
        submission_token=secrets.token_hex(32),
    )


def negotiate(pipe, data: launch.ProviderLaunch) -> pb.Capabilities:
    """Deliver the confidential launch on stdin and bound the authenticated capability probe."""

    # A provider that never reads stdin must not delay the handshake deadline.
    def deliver():
        """Close the one-use pipe even if the provider exits during bootstrap."""
        try:
            with pipe:
                pipe.write(data.SerializeToString())
        except OSError:
            pass  # An exited child cannot complete the authenticated handshake.

    threading.Thread(target=deliver, daemon=True).start()
    metadata = (
        ("authorization", data.capability_token),
        ("x-pythia-launch", data.launch),
        ("x-pythia-instance", data.instance),
    )
    try:
        with channel(data.provider_port, data.provider_certificate) as conn:
            return api.ProviderStub(conn).GetCapabilities(
                pb.Empty(), metadata=metadata, timeout=4, wait_for_ready=True
            )
    except grpc.RpcError as exc:
        raise ValueError("Provider negotiation failed. Check the installation.") from exc


def validate(
    data: launch.ProviderLaunch,
    cap: pb.Capabilities,
    configured: dict[str, WorkerType],
    identity: str,
) -> Session:
    """Bind an instance grant only after matching identity, worker types and resource bounds."""
    types = {w.worker_type for w in cap.workers}
    if (
        cap.contract_major != MAJOR
        or cap.launch != data.launch
        or cap.instance != data.instance
        or not types
        or types != configured.keys()
        or types != set(cap.features)
        or len(types) != len(cap.features)
        or len(types) != len(cap.workers)
    ):
        raise ValueError("Incompatible provider version, identity or worker types")
    for worker in cap.workers:
        spec = configured[worker.worker_type]
        if (
            worker.cpu_slots != 1
            or worker.memory_mib != spec.memory_mib
            or worker.gpu_slots != int(spec.gpu)
            or worker.vram_mib != spec.vram_mib
        ):
            raise ValueError("Incompatible provider worker resources")
    return Session(
        data.launch, data.instance, data.submission_token, Grant(tuple(cap.features), identity)
    )
