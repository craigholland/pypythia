"""Keep host imports on the adapters and preserve executable module names."""

import ast
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

RETIRED = {"backend.rpc", "backend.runtime"}


def retired_imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            prefix = ""
        elif isinstance(node, ast.ImportFrom):
            prefix = f"{node.module}."
        else:
            continue
        for alias in node.names:
            target = ".".join((prefix + alias.name).split(".")[:2])
            if target in RETIRED:
                yield node.lineno, target


def test_host_imports_use_adapters():
    violations = [
        (str(path), line, target)
        for root in ("backend", "tests", "tools")
        for path in Path(root).rglob("*.py")
        for line, target in retired_imports(path.read_text(encoding="utf8"))
    ]
    assert not violations
    for module in RETIRED:
        assert find_spec(module) is None, module


@pytest.mark.parametrize("name", ["rpc", "runtime"])
def test_retired_import_forms(name):
    target = f"backend.{name}"
    for statement in (
        f"import os, {target} as old",
        f"from {target} import value as helper",
        f"from backend import adapters, {name} as old",
    ):
        assert list(retired_imports(f"def load():\n    {statement}")) == [(2, target)]
    assert not list(retired_imports(f"from backend.adapters import {name}"))


@pytest.mark.parametrize("name", ["database", "lifecycle", "server", "worker"])
def test_entry_point_import_without_runtime(name):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYPYTHIA_", "PYTHON"))}
    subprocess.run(
        [sys.executable, "-B", "-c", f"from backend.{name} import main; assert callable(main)"],
        env=env,
        check=True,
        timeout=30,
    )
