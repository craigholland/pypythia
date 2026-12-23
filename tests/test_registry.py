"""Worker registration, authorization and compatible host projections."""

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from provider_settings import declaration, settings

from backend.domain.capacity import WorkerType
from backend.domain.diagnostic import Caller, Diagnostic, Grant, Receipt, Stored
from backend.domain.errors import Draining
from backend.research_engine.engine import Engine


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    return settings(
        tmp_path,
        declaration("maple", [sys.executable, "-B"]),
        declaration("alder", [sys.executable, "-B"], gpu=True),
    )


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("identity", None),
        ("identity", " "),
        ("identity", ".."),
        ("command", None),
        ("command", []),
        ("command", [sys.executable]),
        ("command", [sys.executable, " "]),
        ("command", [sys.executable, 0]),
        ("command", ["relative.exe", "arg"]),
        ("command", [sys.executable, "arg\0"]),
        ("working_directory", None),
        ("working_directory", "."),
        ("working_directory", sys.executable),
        ("workers", []),
    ],
)
def test_invalid_provider_settings(config, field, bad):
    from backend.workers.launch import registry

    config[field] = bad
    with pytest.raises(ValueError, match="provider"):
        registry(True, config, 4096)
    assert registry(False, config, 4096).provider is None


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("worker_type", "maple"),
        ("worker_type", "cpu"),
        ("worker_type", "gpu"),
        ("worker_type", "../path"),
        ("label", " "),
        ("memory_mib", 4097),
        ("memory_mib", True),
        ("cpu_slots", 2),
        ("cpu_slots", False),
        ("gpu_slots", 2),
        ("gpu_slots", 0),
        ("vram_mib", 0),
        ("vram_mib", -1),
        ("accepts_input_ref", 1),
        ("command", ["relative.exe", "arg"]),
    ],
)
def test_invalid_worker_settings(config, field, bad):
    from backend.workers.launch import registry

    config["workers"][1][field] = bad
    with pytest.raises(ValueError):
        registry(True, config, 4096)


@pytest.fixture
def submission():
    task = Diagnostic(str(uuid4()), "a" * 64, "maple", b"opaque")
    store, host = Mock(), Mock()
    host.registry = {
        "maple": WorkerType("maple", "Sample", 256, provider=True, accepts_input_ref=True)
    }
    host.grant = Grant(("maple",), "alpha")
    host.compute.return_value = Receipt(12, 34, 56)
    store.lookup.return_value = None
    store.commit.side_effect = lambda record: record
    return task, Engine(task.dataset, store, host), store, host


@pytest.mark.parametrize(
    "scope",
    [Caller("provider", "beta"), Caller("desktop"), Caller("unverified"), Caller("provider")],
)
@pytest.mark.parametrize("race", [False, True])
def test_denied_even_on_insert_conflict(submission, scope, race):
    task, engine, store, host = submission
    other = Stored(task, Receipt(1, 2, 3), scope)
    if race:
        store.commit.side_effect = lambda _: other
    else:
        store.lookup.return_value = other
    with pytest.raises(PermissionError):
        engine.submit(task, host.grant)
    assert host.compute.call_count == store.commit.call_count == int(race)


def test_declaration_must_support_opaque_input(submission):
    task, engine, store, host = submission
    host.registry["maple"] = replace(host.registry["maple"], accepts_input_ref=False)
    with pytest.raises(PermissionError):
        engine.submit(task, host.grant)
    host.compute.assert_not_called()
    store.commit.assert_not_called()


def test_inflight_replacement_may_only_share_its_own_result(submission):
    task, engine, store, host = submission
    old = host.grant
    entered, joined = threading.Event(), threading.Event()

    def compute(_):
        entered.set()
        assert joined.wait(4)
        return Receipt(12, 34, 56)

    def remaining():
        joined.set()
        return 3

    host.compute.side_effect = compute
    with ThreadPoolExecutor(2) as threads:
        original = threads.submit(engine.submit, task, old)
        assert entered.wait(3)
        host.grant = Grant(old.features, "other")
        with pytest.raises(ValueError):
            engine.submit(task, host.grant)
        host.grant = Grant(("alder",), old.provider_id)
        assert engine.submit(task, host.grant, time_left=remaining) == Receipt(12, 34, 56)
        with pytest.raises(Draining):
            original.result(timeout=3)
    store.commit.assert_called_once_with(
        Stored(task, Receipt(12, 34, 56), Caller("provider", "alpha"))
    )
    host.compute.assert_called_once()


def test_catalog_and_legacy_projection(config, monkeypatch):
    from backend.api.platform import Platform
    from backend.workers.host import Host

    monkeypatch.setenv("PYPYTHIA_LAUNCH", "a" * 32)
    monkeypatch.setenv("PYPYTHIA_SUPERVISOR", str(os.getpid()))
    host = Host("b" * 64, Path("fixture"), True, config, 4096)
    host.pool.inventory = Mock(
        return_value=(
            {"cpu": [12], "maple": [], "gpu": [7]},
            [("cpu", "replacement", 0, True), ("maple", "cooldown", 30, False)],
        )
    )
    host.provider = Mock(features=("maple", "alder"), reason="ready")
    api = Platform(Engine(host.pool.version, Mock(ready=lambda: True), host))
    health = api.health()
    assert list(health.features) == ["diagnostic"]
    assert [w.worker_type for w in health.worker_recovery] == ["cpu"]
    catalog = {w.requirements.worker_type: w for w in health.worker_catalog.types}
    assert list(catalog) == ["cpu", "gpu", "maple", "alder"]
    assert catalog["cpu"].available and catalog["cpu"].HasField("recovery")
    assert not catalog["maple"].available and catalog["maple"].recovery.retry_after_seconds == 30
    assert not catalog["alder"].available and catalog["alder"].requirements.gpu_slots == 1
    host.pool.inventory.return_value = ({"cpu": [12], "maple": [123]}, [])
    assert api.health().worker_catalog.types[2].available
    host.provider.features = ()
    assert not api.health().worker_catalog.types[2].available
    host.close()


def test_public_sources_have_no_provider_name_binding():
    paths = [
        *Path("backend").rglob("*.py"),
        *Path("docs").rglob("*.md"),
        Path("README.md"),
        Path("client/src/lib.rs"),
        Path("cli/src/main.rs"),
        Path("frontend/src/health.ts"),
        Path("frontend/src/main.tsx"),
    ]
    for path in paths:
        source = path.read_text(encoding="utf8")
        for forbidden in (
            "pythia_core.provider",
            '"extension"',
            '"extension-gpu"',
            "`extension`",
            "`extension-gpu`",
        ):
            assert forbidden not in source, path
