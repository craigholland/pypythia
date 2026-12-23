"""Verify the locked contract wheel before any client consumes its files."""

import argparse
import json
import sys
import tomllib
from hashlib import sha256
from importlib import metadata, util
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

ROOT = Path(__file__).resolve().parents[1]
NAME = "pypythia-grpc"


class Release(TypedDict):
    """Reviewed wheel identity and hashes of its pythia_api files."""

    version: str
    sha256: str
    files: dict[str, str]


def check_lock(root: Path) -> Release:
    """Match the manifest and uv lock to the reviewed release and return its file hashes."""
    release: Release = json.loads((root / "tools/contract-release.json").read_bytes())
    version = release["version"]
    url = (
        f"https://github.com/craigholland/{NAME}/releases/download/{version}/"
        f"pypythia_grpc-{version}-py3-none-any.whl"
    )
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    packages = [p for p in lock["package"] if p["name"] == NAME]
    if (
        f"{NAME}[grpc]=={version}" not in project["project"]["dependencies"]
        or project["tool"]["uv"]["sources"].get(NAME) != {"url": url}
        or len(packages) != 1
        or packages[0].get("version") != version
        or packages[0].get("source") != {"url": url}
        or packages[0].get("wheels") != [{"url": url, "hash": "sha256:" + release["sha256"]}]
    ):
        raise ValueError(
            f"Restore the reviewed {NAME} {version} URL, version and hash in pyproject.toml and uv.lock"
        )
    return release


def verify_tree(folder: Path, expected: dict[str, str]) -> dict[str, bytes]:
    """Read exactly the expected tree, rejecting stale paths and modified payloads."""
    if folder.is_symlink() or folder.is_junction():
        raise ValueError(f"Unexpected link at {folder.name}")
    actual = set()
    for path in folder.rglob("*"):
        relative = path.relative_to(folder)
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Unexpected link at {relative}")
        if (
            folder.name == "pythia_api"
            and path.parent.name == "__pycache__"
            and path.suffix == ".pyc"
        ):
            continue
        if path.is_file():
            actual.add(relative.as_posix())
    if actual != expected.keys():
        changed = sorted(actual.symmetric_difference(expected))
        raise ValueError(f"Missing or stale {folder.name} files: {', '.join(changed)}")
    contents = {}
    for name, digest in expected.items():
        data = (folder / name).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"Modified {folder.name}/{name}")
        contents[name] = data
    return contents


def installed(root: Path, release: Release) -> dict[str, bytes]:
    """Verify distribution identity and payload without importing generated code."""
    if (root / "pythia_api").exists() or (root / "pythia_api.py").exists():
        raise ValueError("Move the old checkout-local pythia_api aside before building")
    packages = list(metadata.distributions(name=NAME))
    if len(packages) != 1 or packages[0].version != release["version"]:
        raise ValueError(f"Expected exactly one installed {NAME} {release['version']}")
    package = Path(str(packages[0].locate_file("pythia_api")))
    spec = util.find_spec("pythia_api")
    if not spec or spec.origin != str(package / "__init__.py"):
        raise ValueError("Unexpected pythia_api import path")
    files = verify_tree(package, release["files"])
    return {
        name.removeprefix("contracts/"): data
        for name, data in files.items()
        if name.startswith("contracts/")
    }


def prepare(root: Path, *, create: bool = False) -> None:
    """Publish an absent resource tree together, never repair an existing one."""
    release = check_lock(root)
    resources = installed(root, release)
    target = root / "contracts"
    if create and not target.exists():
        with TemporaryDirectory(dir=root) as temporary:
            staged = Path(temporary) / "contracts"
            for name, data in resources.items():
                path = staged / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            staged.rename(target)
    verify_tree(target, {name: sha256(data).hexdigest() for name, data in resources.items()})


def main() -> None:
    """Stop before compilation on lock, installed-package or resource drift."""
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--lock-only", action="store_true")
    flags.add_argument("--prepare", action="store_true")
    options = parser.parse_args()
    try:
        if options.lock_only:
            check_lock(ROOT)
        else:
            prepare(ROOT, create=options.prepare)
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(
            f"Contract check failed: {error}. Check the release pin, reinstall {NAME} "
            "with uv sync --locked --reinstall-package pypythia-grpc if needed, "
            "move stale contracts/ aside and rerun tools/check.ps1."
        )


if __name__ == "__main__":
    main()
