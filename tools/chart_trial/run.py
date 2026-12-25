"""Stage one isolated, offline WebView2 comparison. See docs/chart-trial.md."""

import argparse
import json
import os
import subprocess
import tarfile
import tempfile
from hashlib import sha256
from pathlib import Path
from threading import Timer
from time import perf_counter

import psutil

from tools.chart_trial.fixture import fixture

HERE = Path(__file__).resolve().parent
HOST = HERE.parents[1] / "target/debug/examples/chart_trial.exe"
PACKAGES = {
    "lightweight": (
        "lightweight-charts-5.4.0.tgz",
        "ff38a8ed10ef586de90430241f94542a42896c5c24d358aa4978dfb170b4e7f3",
        "lightweight-charts.standalone.production.js",
    ),
    "echarts": (
        "echarts-6.1.0.tgz",
        "681aff88cc1038c3fa941a3a53d1b177a52250b05335efc607d6105ae13be481",
        "echarts.min.js",
    ),
}


def bundle(directory: Path, name: str) -> bytes:
    """Read only the pinned standalone member. Never install or extract the package."""
    archive, expected, member = PACKAGES[name]
    with (directory / archive).open("rb") as stream:
        if sha256(stream.read()).hexdigest() != expected:
            raise ValueError(f"Unexpected {archive} digest")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as package:
            asset = package.extractfile("package/dist/" + member)
            if not asset:
                raise ValueError("Missing browser bundle")
            return asset.read()


def sample(host: psutil.Process) -> tuple[float, int, set[psutil.Process]]:
    """Sample cumulative CPU seconds and private bytes for this host and its descendants."""
    seconds = 0.0
    memory = 0
    tree = {host, *host.children(recursive=True)}
    for process in tree:
        cpu = process.cpu_times()
        seconds += cpu.user + cpu.system
        memory += process.memory_info().private
    return seconds, memory, tree


def measure(work: Path, mode: str) -> dict:
    """Measure between the warm-up barrier and last view, rejecting incomplete trials."""
    env = os.environ | {"WEBVIEW2_USER_DATA_FOLDER": str(work / "webview")}
    with subprocess.Popen(
        [HOST, mode],
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
    ) as child:
        timer = Timer(30, child.kill)
        timer.start()
        views = []
        processes: set[psutil.Process] = set()
        try:
            assert child.stdout and child.stdin
            host = psutil.Process(child.pid)
            for line in child.stdout:
                if line.startswith("START"):
                    start = perf_counter()
                    cpu, memory, processes = sample(host)
                elif line.startswith("VIEW "):
                    views.append(json.loads(line[5:]))
                    if len(views) == (2 if mode == "dual" else 1):
                        after, final, last = sample(host)
                        elapsed = perf_counter() - start
                        child.stdin.close()
                        if last != processes:
                            raise RuntimeError("Process set changed during measurement")
            if child.wait() or len(views) != (2 if mode == "dual" else 1):
                raise RuntimeError("Incomplete trial")
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()
            if psutil.wait_procs(processes, timeout=5)[1]:
                raise RuntimeError("Trial processes still own the isolated profile")
    return {
        "views": views,
        "cpu_cores": round((after - cpu) / elapsed, 3),
        "private_MiB": [round(value / 2**20, 1) for value in (memory, final)],
    }


def main() -> None:
    """Build one local page in a fresh profile, run, and emit only aggregate measurements."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("library", choices=PACKAGES)
    parser.add_argument("mode", choices=["hidden", "single", "dual"])
    options = parser.parse_args()
    js = bundle(options.archives, options.library)
    data = json.dumps(fixture(), separators=(",", ":")).encode()
    page = (HERE / "trial.html").read_bytes()
    page = page.replace(b"/*LIBRARY*/", js).replace(b"/*DATA*/", data)
    page = page.replace(b"/*CODE*/", (HERE / "trial.js").read_bytes())
    page = page.replace(b"/*HIDDEN*/", b"true" if options.mode == "hidden" else b"false")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        (work / "trial.html").write_bytes(page)
        stats = measure(work, options.mode)
    print(
        json.dumps(
            {
                "library": options.library,
                "mode": options.mode,
                "bytes": len(data),
                "fixture_sha256": sha256(data).hexdigest(),
                **stats,
            }
        )
    )


if __name__ == "__main__":
    main()
