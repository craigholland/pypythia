"""Resolve local storage. Only the runtime root is needed to find settings."""

import os
from dataclasses import dataclass
from pathlib import Path


def runtime_root() -> Path:
    home = os.getenv("PYPYTHIA_HOME")
    runtime = os.getenv("PYPYTHIA_RUNTIME")
    if bool(home) == bool(runtime):
        raise ValueError("Set exactly one of PYPYTHIA_HOME or PYPYTHIA_RUNTIME")
    root = Path(runtime) if runtime else Path(os.environ["PYPYTHIA_HOME"]) / "Runtime"
    if not root.is_absolute():
        raise ValueError("Use an absolute runtime location")
    return root.resolve()


def credential(name: str) -> Path:
    return runtime_root() / "Credentials" / name


def control(name: str) -> Path:
    folder = "Config" if name in {"settings.json", "active.json"} else "State"
    return runtime_root() / folder / name


def log(name: str) -> Path:
    return runtime_root() / "Logs" / name


@dataclass(frozen=True)
class Storage:
    runtime: Path
    postgresql: Path
    datasets: Path

    @property
    def data(self) -> Path:
        return self.postgresql / "Data"

    @classmethod
    def new(cls, postgresql: Path | None, datasets: Path | None):
        runtime = runtime_root()
        if os.getenv("PYPYTHIA_HOME") and any(
            (runtime.parent / file).exists() for file in ("settings.json", "Config/settings.json")
        ):
            raise ValueError("Existing development home. Choose a fresh PYPYTHIA_HOME.")
        roots = cls(
            runtime,
            (postgresql or runtime.parent / "PostgreSQL").resolve(),
            (datasets or runtime.parent / "Datasets").resolve(),
        )
        roots.validate()
        for root in roots.directories():
            if root.exists():
                raise ValueError(f"Choose a new storage root outside existing data: {root}")
        return roots

    @classmethod
    def configured(cls, settings: dict):
        saved = settings["roots"]
        roots = cls(*(Path(saved[key]) for key in ("runtime", "postgresql", "datasets")))
        if roots.runtime != runtime_root():
            raise ValueError("Settings belong to another runtime")
        roots.validate()
        return roots

    def directories(self):
        return self.runtime, self.postgresql, self.datasets

    def initialize(self, protect):
        for root in self.directories():
            root.mkdir(parents=True)
            protect(root)
        for folder in ("Config", "Credentials", "State", "Logs", "Requests"):
            (self.runtime / folder).mkdir()
        for folder in ("Staging", "Published", "Manifests"):
            (self.datasets / folder).mkdir()

    def settings(self):
        return {
            "runtime": str(self.runtime),
            "postgresql": str(self.postgresql),
            "datasets": str(self.datasets),
        }

    def validate(self):
        for root in self.directories():
            if not root.is_absolute() or root.resolve() != root:
                raise ValueError("Expected a resolved storage root")
            for parent in (root, *root.parents):
                if (parent / ".git").exists() or (
                    (parent / "HEAD").is_file() and (parent / "objects").is_dir()
                ):
                    raise ValueError("Choose storage roots outside Git")
        for index, root in enumerate(self.directories()):
            for other in self.directories()[index + 1 :]:
                if root.is_relative_to(other) or other.is_relative_to(root):
                    raise ValueError("Storage roots must be separate and non-overlapping")
