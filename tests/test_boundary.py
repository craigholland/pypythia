import ast
from pathlib import Path

import pytest


@pytest.mark.parametrize("module", ["market", "research"])
def test_domain_imports(module):
    tree = ast.parse(Path(f"backend/{module}.py").read_text(encoding="utf8"))
    forbidden = {
        "backend",
        "win32job",
        "grpc",
        "psycopg",
        "pythia_api",
        "subprocess",
        "multiprocessing",
        "msvcrt",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {n.name.split(".")[0] for n in node.names} & forbidden
        if isinstance(node, ast.ImportFrom):
            assert not node.level and (node.module or "").split(".")[0] not in forbidden
