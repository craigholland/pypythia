"""Wire compatibility, negotiation policy and live loopback credential boundaries."""

import os
import socket
import sys
from unittest.mock import Mock

import grpc
import pytest
from provider_settings import declaration, settings
from test_live_workers import install_provider

from backend.domain.capacity import WorkerType
from backend.domain.diagnostic import Receipt
from pythia_api.v1 import launch_pb2
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


def test_reply_publication_race_does_not_repeat_submission(tmp_path, monkeypatch):
    from pathlib import Path

    from test_live_provider import request

    reader = Mock(side_effect=[FileNotFoundError(), PermissionError(), '{"rows":65536}'])
    monkeypatch.setattr(Path, "read_text", reader)
    assert request(tmp_path, {"key": "once"}) == {"rows": 65536}
    assert reader.call_count == 3
    assert len(list(tmp_path.glob("*.request"))) == 1


def test_versioned_contract():
    # Protobuf scalar type numbers are part of the published descriptor format.
    messages = {
        launch_pb2.ProviderLaunch: "contract_major:13 launch:9 instance:9 dataset:9 backend_port:13 provider_port:13 backend_certificate:12 provider_certificate:12 provider_key:12 capability_token:9 submission_token:9",
        pb.Capabilities: "contract_major:13 features:9* instance:9 launch:9 workers:WorkerRequirement*",
        pb.WorkerRequirement: "worker_type:9 cpu_slots:13 memory_mib:13 gpu_slots:13 vram_mib:13",
        pb.ProviderSubmission: "submission_id:9 dataset:9 worker_type:9 input_ref:12",
        pb.Health: "contract_major:13 backend_pid:13 supervisor_pid:13 cpu_pids:13* gpu_pid:13 gpu_configured:8 provider_enabled:8 provider_ready:8 provider_status:9 features:9* dataset:9 database_ready:8 launch:9 worker_recovery:WorkerRecovery* gpu_enabled:8 worker_catalog:WorkerCatalog resources:ResourceTelemetry event_feed:RuntimeFeedStatus",
        pb.WorkerCatalog: "types:WorkerType*",
        pb.WorkerType: "requirements:WorkerRequirement label:9 owner:14 accepts_input_ref:8 available:8 recovery:Recovery",
        pb.ResourceTelemetry: "machine:ResourceSample job:ResourceSample gpu:ResourceSample",
        pb.ResourceSample: "observed_at_unix_ms:3 utilization_percent:1 memory_used_bytes:4 memory_limit_bytes:4",
        pb.RuntimeFeedStatus: "available:8 history_incomplete:8",
        pb.RuntimeCursor: "generation:9 sequence:4",
        pb.RuntimeEventRequest: "after:RuntimeCursor limit:13",
        pb.RuntimeEventPage: "events:RuntimeEvent* next:RuntimeCursor has_more:8 gap:14",
        pb.RuntimeEvent: "sequence:4 event_id:9 occurred_at_unix_ms:3 launch:9 component:9 severity:14 kind:14 reason_code:9 worker_type:9",
        pb.WorkerRecovery: "worker_type:9 reason:9 retry_after_seconds:13 available:8",
        pb.Submission: "submission_id:9 dataset:9 executor:9",
        pb.Receipt: "submission_id:9 row_count:4 checksum:4 worker_pid:13",
    }
    for message, layout in messages.items():
        assert message.DESCRIPTOR.full_name == f"pythia.v1.{message.__name__}"
        for number, field in enumerate(layout.split(), 1):
            item = message.DESCRIPTOR.fields_by_number[number]
            kind = item.message_type.name if item.message_type else item.type
            assert field == f"{item.name}:{kind}" + ("*" if item.is_repeated else "")
    for name, method, request, response in [
        ("Provider", "GetCapabilities", pb.Empty, pb.Capabilities),
        ("ProviderGateway", "SubmitDiagnostic", pb.ProviderSubmission, pb.Receipt),
        ("Platform", "SubmitDiagnostic", pb.Submission, pb.Receipt),
        ("Platform", "GetReceipt", pb.Submission, pb.Receipt),
        ("Platform", "GetHealth", pb.Empty, pb.Health),
        ("Platform", "SetGpu", pb.GpuRequest, pb.Health),
        ("Platform", "GetRuntimeEvents", pb.RuntimeEventRequest, pb.RuntimeEventPage),
    ]:
        service = pb.DESCRIPTOR.services_by_name[name]
        rpc = service.methods_by_name[method]
        assert service.full_name == f"pythia.v1.{name}"
        assert not rpc.client_streaming and not rpc.server_streaming
        assert rpc.input_type == request.DESCRIPTOR and rpc.output_type == response.DESCRIPTOR


@pytest.mark.parametrize(
    "fault",
    ["launch", "instance", "cpu", "gpu", "vram", "memory", "duplicate", "missing", "unregistered"],
)
def test_incompatible_declarations(tmp_path, monkeypatch, fault):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    from backend.adapters.provider import validate

    data = launch_pb2.ProviderLaunch(launch="current", instance="new")
    cap = pb.Capabilities(
        launch=data.launch, instance=data.instance, contract_major=1, features=["extension"]
    )
    cpu = cap.workers.add(worker_type="extension", cpu_slots=1, memory_mib=512)
    gpu = cap.workers.add(
        worker_type="extension-gpu", cpu_slots=1, memory_mib=512, gpu_slots=1, vram_mib=256
    )
    cap.features.append(gpu.worker_type)
    commands = {
        "extension": WorkerType("extension", "Sample", 512, provider=True),
        "extension-gpu": WorkerType("extension-gpu", "Device", 512, 256, provider=True),
    }
    assert validate(data, cap, commands, "lab").features == tuple(cap.features)
    match fault:
        case "launch":
            cap.launch = "old"
        case "instance":
            cap.instance = "old"
        case "cpu":
            cpu.cpu_slots = 0
        case "gpu":
            gpu.gpu_slots = 0
        case "vram":
            cpu.vram_mib = 1
        case "memory":
            cpu.memory_mib = 513
        case "duplicate":
            cap.workers.append(cpu)
        case "missing":
            cap.ClearField("workers")
        case "unregistered":
            commands.pop("extension-gpu")
    with pytest.raises(ValueError, match="Incompatible"):
        validate(data, cap, commands, "lab")


def denied(call, request, headers, expected=grpc.StatusCode.UNAUTHENTICATED):
    with pytest.raises(grpc.RpcError) as error:
        call(request, metadata=headers, timeout=3)
    assert error.value.code() == expected


def metadata(data, token):
    return (
        ("authorization", token),
        ("x-pythia-launch", data.launch),
        ("x-pythia-instance", data.instance),
    )


def assert_identity(call, request, data, token):
    valid = metadata(data, token)
    for index in (1, 2):
        stale = list(valid)
        stale[index] = (valid[index][0], "previous")
        denied(call, request, stale, grpc.StatusCode.FAILED_PRECONDITION)
        del stale[index]
        denied(call, request, stale, grpc.StatusCode.FAILED_PRECONDITION)
    denied(call, request, valid + valid[:1])


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    if os.getenv("PYPYTHIA_LIVE") != "1":
        pytest.skip("requires isolated TLS services")
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path / "runtime"))
    monkeypatch.setenv("PYPYTHIA_LAUNCH", "current")
    from backend.adapters import database, paths, runtime
    from backend.workers import processes

    paths.Storage.new(None, None).initialize(database.protect)
    database.credentials()
    with socket.socket() as host, socket.socket() as provider:
        for sock in (host, provider):
            sock.bind(("127.0.0.1", 0))
        runtime.write(
            "settings.json", dict(port=host.getsockname()[1], extport=provider.getsockname()[1])
        )
    root = tmp_path / "provider"
    install_provider(root, monkeypatch)
    from backend.workers.launch import registry

    config = settings(root, declaration("quartz", [sys.executable, "-B"]))
    host_provider = processes.Provider("a" * 64, registry(True, config, 4096))
    captured = []
    original = processes.bootstrap

    def capture(dataset):
        data = original(dataset)
        captured.append(data)
        return data

    monkeypatch.setattr(processes, "bootstrap", capture)
    try:
        yield host_provider, captured, root
    finally:
        host_provider.close()


def test_incompatible_process_never_authorized(deployment):
    provider, _, root = deployment
    (root / "incompatible").touch()
    with pytest.raises(ValueError, match="Incompatible"):
        provider.start()
    assert provider.proc is None and provider.active is None and provider.ready_since is None


def test_scoped_credentials(deployment):
    from backend.adapters.rpc import channel, serve
    from backend.adapters.rpc import metadata as client_metadata
    from backend.api.platform import Gateway, Platform

    provider, captured, _ = deployment
    provider.start()
    first = captured[-1]
    provider.close()
    provider.start()
    data = captured[-1]
    assert data.instance != first.instance and data.launch == first.launch
    assert data.provider_certificate != data.backend_certificate
    for name in ("provider_certificate", "provider_key", "capability_token", "submission_token"):
        if getattr(first, name) == getattr(data, name):
            pytest.fail(f"Provider reused {name} across sessions")
    engine = Mock()
    engine.submit.return_value = Receipt(1, 2, 3)

    def register(platform, server):
        api.add_PlatformServicer_to_server(platform, server)
        api.add_ProviderGatewayServicer_to_server(Gateway(engine, lambda: provider.active), server)

    server = serve(Platform(engine), register, data.backend_port)
    try:
        with (
            channel(data.backend_port) as host,
            channel(data.provider_port, data.provider_certificate) as peer,
        ):
            client = api.PlatformStub(host)
            capability = api.ProviderStub(peer).GetCapabilities
            submit = api.ProviderGatewayStub(host).SubmitDiagnostic
            request = pb.ProviderSubmission(worker_type="extension", input_ref=b"ref")
            client_token = client_metadata()[0][1]
            assert_identity(capability, pb.Empty(), data, data.capability_token)
            assert_identity(submit, request, data, data.submission_token)
            for token in ("invalid", client_token, data.submission_token, first.capability_token):
                denied(capability, pb.Empty(), metadata(data, token))
            for token in ("invalid", client_token, data.capability_token, first.submission_token):
                denied(submit, request, metadata(data, token))
            for token in ("invalid", data.submission_token, data.capability_token):
                denied(client.SetGpu, pb.GpuRequest(enabled=True), metadata(data, token))
                denied(client.GetReceipt, pb.Submission(), metadata(data, token))
                denied(client.SubmitDiagnostic, pb.Submission(), metadata(data, token))
            denied(capability, pb.Empty(), ())
            denied(submit, request, ())
            denied(client.SetGpu, pb.GpuRequest(), ())
            engine.receipt.assert_not_called()
            engine.submit.assert_not_called()
            engine.set_gpu.assert_not_called()
            assert (
                capability(
                    pb.Empty(), metadata=metadata(data, data.capability_token), timeout=3
                ).instance
                == data.instance
            )
            valid = metadata(data, data.submission_token)
            assert submit(request, metadata=valid, timeout=3).worker_pid == 3
            engine.submit.assert_called_once()
            provider.close()
            denied(submit, request, valid)
            engine.submit.assert_called_once()
    finally:
        server.stop(0).wait()
