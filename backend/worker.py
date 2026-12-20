"""Persistent child. Only a fixed diagnostic is accepted over the parent's pipes."""

import importlib
import json
import os
import sys

from .runtime import HOME


def main():
    import psutil
    import pyarrow as pa

    from .market import load

    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    gpu = sys.argv[1] == "gpu"
    extension = None
    if sys.argv[2] == "enabled":
        extension = importlib.import_module("pythia_extension")
        if extension.CONTRACT_MAJOR != 1:
            raise ValueError("Incompatible worker extension")
    values = load(HOME, (HOME / "dataset").read_text())
    if gpu:
        import cupy as cp

        cp.get_default_memory_pool().set_limit(size=256 * 1024**2)
        values = cp.asarray(values)
    print(json.dumps(os.getpid()), flush=True)
    for line in sys.stdin:
        command = line.strip()
        if command == "extension" and extension is not None:
            checksum = extension.checksum(values)
        elif command == "check":
            checksum = int(values.sum().item())
        else:
            raise ValueError("Unsupported worker command")
        print(json.dumps([len(values), checksum, os.getpid()]), flush=True)


if __name__ == "__main__":
    main()
