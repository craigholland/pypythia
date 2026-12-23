"""Synthetic operator settings for contained test providers."""

import sys


def declaration(key, command, *, gpu=False, memory=256):
    return dict(
        worker_type=key,
        label="Sample " + key,
        command=command,
        cpu_slots=1,
        memory_mib=memory,
        gpu_slots=int(gpu),
        vram_mib=256 if gpu else 0,
        accepts_input_ref=True,
    )


def settings(root, *workers):
    return dict(
        identity="sample-lab",
        working_directory=str(root),
        command=[sys.executable, "-B", "-E", "-s", "-m", "sample_service.provider"],
        workers=list(workers),
    )
