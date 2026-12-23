"""Standalone synthetic provider. Only generated contracts and gRPC are required."""

import importlib.util
import json
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc

from pythia_api.v1 import launch_pb2
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


def metadata(data, token):
    return (
        ("authorization", token),
        ("x-pythia-launch", data.launch),
        ("x-pythia-instance", data.instance),
    )


class Synthetic(api.ProviderServicer):
    def __init__(self, data):
        self.data = data

    def GetCapabilities(self, request, context):
        data = self.data
        for key, value in metadata(data, data.capability_token):
            values = [v for k, v in context.invocation_metadata() if k == key]
            if len(values) != 1 or not secrets.compare_digest(values[0], value):
                code = (
                    grpc.StatusCode.UNAUTHENTICATED
                    if key == "authorization"
                    else grpc.StatusCode.FAILED_PRECONDITION
                )
                context.abort(code, "Provider authorization failed")
        workers = [
            pb.WorkerRequirement(
                worker_type="basalt" if Path("renamed").exists() else "quartz",
                cpu_slots=1,
                memory_mib=256,
            )
        ]
        if Path("gpu").exists():
            workers.append(
                pb.WorkerRequirement(
                    worker_type="prism",
                    cpu_slots=1,
                    memory_mib=512,
                    gpu_slots=1,
                    vram_mib=256,
                )
            )
        return pb.Capabilities(
            contract_major=2 if Path("incompatible").exists() else 1,
            features=[w.worker_type for w in workers],
            instance=data.instance,
            launch=data.launch,
            workers=workers,
        )


def submit(data, plan):
    request = pb.ProviderSubmission(
        submission_id=plan["key"],
        dataset=plan["dataset"],
        worker_type=plan["worker"],
        input_ref=bytes.fromhex(plan["ref"]),
    )
    with grpc.secure_channel(
        f"127.0.0.1:{data.backend_port}", grpc.ssl_channel_credentials(data.backend_certificate)
    ) as channel:
        stub = api.ProviderGatewayStub(channel)
        try:
            receipt = stub.SubmitDiagnostic(
                request, timeout=12, metadata=metadata(data, data.submission_token)
            )
        except grpc.RpcError as exc:
            return {"error": exc.code().name}
        return dict(
            key=receipt.submission_id,
            rows=receipt.row_count,
            checksum=receipt.checksum,
            worker=receipt.worker_pid,
        )


def main():
    assert importlib.util.find_spec("backend") is None
    assert not any(name.startswith(("PYPYTHIA_", "ENABLE_PYTHIA_")) for name in os.environ)
    data = launch_pb2.ProviderLaunch.FromString(sys.stdin.buffer.read())
    assert data.contract_major == 1 and data.capability_token != data.submission_token
    server = grpc.server(ThreadPoolExecutor(2), options=(("grpc.so_reuseport", 0),))
    api.add_ProviderServicer_to_server(Synthetic(data), server)
    server.add_secure_port(
        f"127.0.0.1:{data.provider_port}",
        grpc.ssl_server_credentials([(data.provider_key, data.provider_certificate)]),
    )
    server.start()
    # The test harness supplies synthetic inputs only. No credentials leave the process.
    Path("identity.json").write_text(json.dumps(dict(pid=os.getpid(), dataset=data.dataset)))
    while True:
        for plan in Path.cwd().glob("*.request"):
            result = submit(data, json.loads(plan.read_text()))
            plan.unlink()
            temp = plan.with_suffix(".tmp")
            temp.write_text(json.dumps(result))
            temp.replace(plan.with_suffix(".reply"))
        time.sleep(0.05)


if __name__ == "__main__":
    main()
