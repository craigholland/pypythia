"""Generate ignored Python bindings in the root of this checkout."""

import subprocess
import sys
from pathlib import Path


def main():
    """Run the locked generator at the repository root only when explicitly invoked."""
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            "-Icontracts/proto",
            "--python_out=.",
            "--pyi_out=.",
            "--grpc_python_out=.",
            "contracts/proto/pythia_api/v1/platform.proto",
            "contracts/proto/pythia_api/v1/launch.proto",
            "contracts/proto/pythia_api/v1/worker.proto",
        ],
        cwd=root,
        check=True,
    )


if __name__ == "__main__":
    main()
