"""Check research dependencies without importing the Windows host."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

DOMAIN = Path("backend/domain")
MARKET = Path("backend/market_data")
INFRASTRUCTURE = {
    "_winapi",
    "ctypes",
    "msvcrt",
    "nt",
    "ntsecuritycon",
    "pythoncom",
    "pywintypes",
    "winreg",
    "grpc",
    "grpc_tools",
    "pythia_api",
    "socket",
    "psycopg",
    "psycopg2",
    "sqlite3",
    "sqlalchemy",
    "asyncpg",
    "multiprocessing",
    "subprocess",
    "psutil",
    "concurrent",
    "threading",
}


def forbidden_imports(source: str, package: str):
    layer = ".".join(package.split(".")[:2])
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names = [f"{base}.{item.name}" for item in node.names]
        else:
            continue
        for name in names:
            root = name.split(".")[0]
            if root == "backend":
                if name != layer and not name.startswith(layer + "."):
                    yield node.lineno, name
            elif root == "os" and layer == "backend.domain":
                yield node.lineno, name
            elif root in INFRASTRUCTURE or root.startswith("win32"):
                yield node.lineno, name


def test_domain_packages():
    for name in ("expressions", "indicators", "strategy", "backtest", "statistics"):
        init = DOMAIN / name / "__init__.py"
        assert ast.get_docstring(ast.parse(init.read_text(encoding="utf8"))), init


@pytest.mark.parametrize("root", [DOMAIN, MARKET])
def test_research_imports(root):
    assert (root / "__init__.py").is_file()
    for path in root.rglob("*.py"):
        package = ".".join(path.parent.parts)
        violations = list(forbidden_imports(path.read_text(encoding="utf8"), package))
        assert not violations, (path, violations)


@pytest.mark.parametrize(
    "statement",
    [
        "import math, win32job as job",
        "from grpc import StatusCode",
        "import psycopg",
        "from subprocess import Popen",
        "from os import spawnv",
        "from backend.adapters import ledger",
        "from ... import workers",
        "from ...adapters.runtime import connection",
    ],
)
def test_detect_infrastructure(statement):
    assert list(forbidden_imports(statement, "backend.domain.strategy"))


def test_allow_domain_imports():
    assert not list(
        forbidden_imports("from ..diagnostic import Diagnostic", "backend.domain.strategy")
    )
