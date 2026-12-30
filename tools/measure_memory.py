"""Compare isolated Windows one-directory builds. Requires psutil in the observer only."""
import argparse
from pathlib import Path
from statistics import median
import subprocess
import time

import psutil


def sample(executable):
    process = subprocess.Popen([str(executable)], cwd=executable.parent)
    try:
        observed = psutil.Process(process.pid)
        time.sleep(11)
        readings = []
        for index in range(13):
            if process.poll() is not None:
                raise RuntimeError(f"The child exited with code {process.returncode}")
            info = observed.memory_full_info()
            readings.append((info.uss, info.wset, info.private, info.peak_wset))
            if index < 12:
                time.sleep(.5)
        return tuple(median(column) / 2**20 for column in zip(*readings))
    finally:
        # Only the process created above. Never close another running instance.
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def report(label, values):
    print(label, *(f"{v:.3f}" for v in values), sep=",", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", type=Path, nargs="+", help="Paths to GlassIsland.exe, oldest first")
    parser.add_argument("--rounds", type=int, default=4)
    args = parser.parse_args()
    paths = [p.resolve(strict=True) for p in args.builds]
    if args.rounds < 1 or not all(p.is_file() and p.name.lower() == "glassisland.exe" for p in paths):
        parser.error("Provide GlassIsland.exe paths and at least one round")
    runs = [[] for _ in paths]
    print("build,USS_MiB,working_set_MiB,private_commit_MiB,peak_working_set_MiB", flush=True)
    for r in range(args.rounds):
        for index in range(len(paths))[::1 if r % 2 == 0 else -1]:
            values = sample(paths[index])
            runs[index].append(values)
            report(f"build-{index+1} run-{r+1}", values)
    for index, rows in enumerate(runs, 1):
        report(f"build-{index} median", map(median, zip(*rows)))


if __name__ == "__main__":
    main()
