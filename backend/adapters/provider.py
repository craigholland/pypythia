"""Issue a fresh pair of directional credentials for one provider process."""

import os
import secrets
import threading
from dataclasses import dataclass

import grpc

from pythia_api.v1 import launch_pb2 as launch
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

from .database import tls_identity
from .paths import credential
from .rpc import MAJOR, channel
from .runtime import read


@dataclass(frozen=True, repr=False)
class Session:
    launch: str
    instance: str
    token: str
    features: tuple[str, ...]


def bootstrap(dataset: str) -> launch.ProviderLaunch:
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
    # A provider that never reads stdin must not delay the handshake deadline.
    def deliver():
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
    data: launch.ProviderLaunch, cap: pb.Capabilities, configured: set[str], limit: int
) -> Session:
    types = {w.worker_type for w in cap.workers}
    if (
        cap.contract_major != MAJOR
        or cap.launch != data.launch
        or cap.instance != data.instance
        or "extension" not in types
        or types != configured
        or types != set(cap.features)
        or len(types) != len(cap.features)
        or len(types) != len(cap.workers)
    ):
        raise ValueError("Incompatible provider version, identity or worker types")
    for worker in cap.workers:
        gpu = worker.worker_type == "extension-gpu"
        if (
            worker.cpu_slots != 1
            or not 0 < worker.memory_mib <= limit
            or worker.gpu_slots != int(gpu)
            or bool(worker.vram_mib) != gpu
        ):
            raise ValueError("Incompatible provider worker resources")
    return Session(data.launch, data.instance, data.submission_token, tuple(cap.features))
