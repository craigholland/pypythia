"""Check every owned import edge, including helper modules and package exports."""

import ast
import builtins
import os
import subprocess
import sys
from pathlib import Path

import pytest

DOMAIN = Path("backend/domain")
# Every edge from a permitted inner module is checked in turn, including __init__.
PURE = {"dataclasses", "enum", "math", "re", "typing", "uuid", "collections", "decimal"}
INNER = {
    "backend": set(),
    "backend.domain": PURE,
    "backend.research_engine": PURE | {"threading", "concurrent"},
    "backend.market_data": {
        "hashlib",
        "json",
        "os",
        "re",
        "stat",
        "io",
        "pathlib",
        "tempfile",
        "polars",
        "pyarrow",
    },
}


def forbidden(layer, name, module):
    root = name.split(".")[0]
    if root == "pythia_core":
        return True
    if module == "backend.market_data.exclusions" and name in {
        "collections.abc.Iterable",
        "collections.abc.Sequence",
        "dataclasses.dataclass",
        "datetime.datetime",
        "datetime.timedelta",
        "decimal.Decimal",
        "backend.domain.errors.InvalidReview",
        "backend.domain.market_quotes.NONPOSITIVE_SECONDS",
        "backend.domain.market_quotes.RangeExclusion",
        "backend.domain.market_quotes.SecondExclusion",
        "backend.domain.market_time.SourceClock",
        "backend.domain.market_time.micros",
    }:
        return False
    if (
        module in {"backend.market_data.histdata", "backend.market_data.corrections"}
        and name == "backend.domain.errors.InvalidReview"
    ):
        return False
    if module == "backend.market_data.corrections" and name in {
        "collections.abc.Iterable",
        "collections.abc.Sequence",
        "csv",
        "urllib.parse.urlsplit",
        "dataclasses.dataclass",
        "datetime.datetime",
        "datetime.timedelta",
        "decimal.Decimal",
        "backend.domain.market_time.SOURCE_ZONE",
        "backend.domain.market_quotes.SideOrder",
        "backend.domain.market_quotes.SideSwitch",
    }:
        return False
    if module == "backend.market_data.histdata" and (
        name.startswith(("backend.domain.market_quotes.", "backend.domain.market_time."))
        or name
        in {
            "collections.abc.Iterator",
            "dataclasses.dataclass",
            "dataclasses.field",
            "datetime.datetime",
            "datetime.timedelta",
            "decimal.Decimal",
            "zipfile",
            "zlib",
        }
    ):
        return False
    if root == "backend":
        target = ".".join(name.split(".")[:2])
        if layer in INNER:
            return target != layer and not (
                layer == "backend.research_engine" and target == "backend.domain"
            )
        if layer in {"backend.adapters", "backend.workers"}:
            return target in {"backend.server", "backend.api", "backend.research_engine"}
        if layer == "backend.api.platform":
            return not name.startswith(
                (
                    "backend.adapters.provider.Session",
                    "backend.adapters.rpc.",
                    "backend.domain.",
                    "backend.research_engine.",
                )
            )
    if layer == "backend.api.platform" and root in {"psycopg", "psycopg2"}:
        return True
    if layer in INNER:
        if layer == "backend.domain" and root == "datetime":
            # Pure date arithmetic only. The adapter supplies the actual zone rules.
            return name not in {
                "datetime.UTC",
                "datetime.datetime",
                "datetime.timedelta",
                "datetime.timezone",
                "datetime.tzinfo",
            }
        if root == "concurrent":
            return name != "concurrent.futures.Future"
        return root not in INNER[layer]
    return False


def inspect_sources(sources):
    violations = []
    errors = {
        name
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, BaseException)
    }
    owners = {}
    for module, source in sources.items():
        tree = ast.parse(source)
        layer = ".".join(module.split(".")[:2])
        if module == "backend.api.platform":
            layer = module
        production = module.startswith(("backend.", "tools.")) or module == "backend"
        aliases = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom) and node.level:
                    violations.append((module, node.lineno, "relative"))
                    continue
                base = node.module + "." if isinstance(node, ast.ImportFrom) else ""
                for item in node.names:
                    aliases[item.asname or item.name] = item.name
                    if production and forbidden(layer, base + item.name, module):
                        violations.append((module, node.lineno, base + item.name))
            if production and isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                if not (ast.get_docstring(node) or "").strip():
                    violations.append((module, getattr(node, "lineno", 1), "documentation"))
            if isinstance(node, ast.ClassDef):
                bases = set()
                for base in node.bases:
                    if isinstance(base, ast.Subscript):
                        base = base.value
                    name = ast.unparse(base).split(".")[-1]
                    bases.add(aliases.get(name, name))
                owners[module, node.lineno, node.name] = bases
    # Include subclasses of locally defined exceptions, regardless of file order.
    while extra := {name for (_, _, name), bases in owners.items() if bases & errors} - errors:
        errors.update(extra)
    for (module, line, _), bases in owners.items():
        if bases & errors and module != "backend.domain.errors":
            violations.append((module, line, "exception"))
        if "Protocol" in bases and module != "backend.research_engine.contracts":
            violations.append((module, line, "Protocol"))
    return violations


def test_domain_packages():
    for name in ("expressions", "indicators", "strategy", "backtest", "statistics"):
        init = DOMAIN / name / "__init__.py"
        assert ast.get_docstring(ast.parse(init.read_text(encoding="utf8"))), init


def test_research_imports():
    sources = {}
    for root in ("backend", "tests", "tools"):
        for path in Path(root).rglob("*.py"):
            module = ".".join(path.with_suffix("").parts).removesuffix(".__init__")
            sources[module] = path.read_text(encoding="utf8")
    for layer in INNER:
        assert layer in sources
    assert not inspect_sources(sources)


@pytest.mark.parametrize(
    "statement",
    [
        "import math, win32job as job",
        "from grpc import StatusCode",
        "import psycopg",
        "from subprocess import Popen",
        "from os import spawnv",
        "from backend.adapters import ledger",
        "from zoneinfo import ZoneInfo",
        "import tzdata",
        "from ... import workers",
        "from ...adapters.runtime import connection",
        "from pythia_api.v1 import platform_pb2",
        "import pythia_core",
        "from backend import runtime",
    ],
)
@pytest.mark.parametrize("layer", ["backend.domain", "backend.research_engine"])
def test_detect_infrastructure(statement, layer):
    sources = {
        layer: f"'Entry'\nfrom {layer}.helper import work",
        layer + ".helper": "'Helper'\n" + statement,
    }
    assert inspect_sources(sources)[0][:2] == (layer + ".helper", 2)


@pytest.mark.parametrize(
    ("module", "source", "violation"),
    [
        ("backend.api.platform", "import psycopg", "psycopg"),
        ("backend.api.platform", "from backend import runtime", "backend.runtime"),
        ("backend.api.platform", "from backend.adapters import ledger", "backend.adapters.ledger"),
        ("backend.adapters.helper", "import backend.api", "backend.api"),
        ("backend.workers", "import pythia_core", "pythia_core"),
        ("backend.market_data.histdata", "import psycopg", "psycopg"),
        (
            "backend.market_data.histdata",
            "import backend.adapters.runtime",
            "backend.adapters.runtime",
        ),
        (
            "backend.market_data.histdata",
            "import backend.domain.diagnostic",
            "backend.domain.diagnostic",
        ),
        ("backend.market_data.fixture", "import zipfile", "zipfile"),
        (
            "backend.domain",
            "from backend.research_engine import engine",
            "backend.research_engine.engine",
        ),
        ("tests.driver", "from . import peer", "relative"),
        ("backend.adapters", "from typing import Protocol as P\nclass X(P): 'Example'", "Protocol"),
        ("backend.api", "class Bad(ValueError): 'Example'", "exception"),
        ("backend.api", "def f(): pass", "documentation"),
    ],
)
def test_detect_misplaced_code(module, source, violation):
    assert inspect_sources({module: "'Example'\n" + source})[0][2] == violation


def test_allow_domain_imports():
    assert not inspect_sources(
        {
            "backend.research_engine.engine": "'Service'\nfrom backend.domain import diagnostic",
            "backend.domain.strategy": "'Rules'\nfrom backend.domain.diagnostic import Diagnostic",
            "backend.market_data.fixture": "'Storage'\nimport pyarrow.parquet",
            "backend.adapters.ledger": "'Store'\nimport psycopg",
            "backend.domain.errors": "'Errors'\nclass Bad(ValueError): 'Invalid input'",
            "backend.research_engine.contracts": "'Ports'\nfrom typing import Protocol\nclass Store(Protocol): 'Store'",
            "tests.test_example": "def test_example(): pass",
        }
    )


def test_clean_application_and_adapter_imports(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYPYTHIA_", "PYTHON"))}
    env["OMP_NUM_THREADS"] = "7"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-S",
            "-c",
            """
import os, sys
before = dict(os.environ)
from backend.research_engine.engine import Engine
from backend.domain.diagnostic import Diagnostic, Receipt
from backend.adapters import runtime
assert dict(os.environ) == before
assert not any(n.split('.')[0] in {'pythia_api','grpc','psycopg','win32job','pyarrow','polars','numpy'} for n in sys.modules)
class Store:
    def ready(self): return True
    def lookup(self, key): return None
    def commit(self, candidate): return candidate
from backend.domain.capacity import WorkerType
class Workers:
    @property
    def grant(self): raise AssertionError("Built-in CPU must not depend on provider availability")
    registry = {'cpu': WorkerType('cpu','CPU',256)}
    def capacity(self): return 'online'
    def compute(self, task): return Receipt(1, 2, 3)
engine = Engine('a'*64, Store(), Workers())
assert engine.status().capacity == 'online' and engine.status().database_ready
assert engine.submit(Diagnostic('a'*8+'-aaaa-aaaa-aaaa-'+'a'*12,'a'*64,'cpu')) == Receipt(1,2,3)
os.environ['PYPYTHIA_RUNTIME'] = sys.argv[1]
assert str(runtime.HOME) == sys.argv[1]
runtime.limit_threads()
for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','POLARS_MAX_THREADS','ARROW_NUM_THREADS'):
    assert os.environ[key] == '1'
""",
            str(tmp_path.resolve()),
        ],
        env=env,
        check=True,
    )
