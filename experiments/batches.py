"""Collect independent, randomly timed UDP packet batches on T1."""

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.compare import write_csv
from analysis.floor import tune
from control.generate_p4_params import ROOT
from experiments.fanin import ACTIVE, DRAIN, FLOWS, FanInTraffic, flow_sizes
from experiments.floor import deploy
from experiments.shapes import cells, collect_runs

CALIBRATION = (241, 242, 243)
SEEDS = tuple(range(251, 259))
KINDS = {"batch2": 2, "batch4": 4, "batch8": 8}


def arrivals(kind, seed, slot, total):
    """Pick one random time in each batch's proportional share of the active span."""
    rng = random.Random(f"batches-{seed}-{slot}")
    sizes = flow_sizes(total, rng)
    offsets = [(i + 4 * rng.random(), FLOWS) for i in range(0, ACTIVE + DRAIN, 4)]
    limit = KINDS[kind]
    for flow, count in enumerate(sizes):
        for first in range(0, count, limit):
            size = min(limit, count - first)
            time = ACTIVE * (first + rng.random() * size) / count
            offsets.extend([(time, flow)] * size)
    return sorted(offsets)


class BatchTraffic(FanInTraffic):
    kinds = KINDS
    low_total = 160
    schedule = staticmethod(arrivals)


def setup(directory):
    from analysis.batches import prepare

    root = Path(tempfile.mkdtemp(prefix="batches-", dir=ROOT / "build"))
    print(root, flush=True)
    shutil.copyfile(ROOT / "config/change.yaml", root / "config.yaml")
    deploy(root, prepare(directory, root), seeds=SEEDS)
    write_csv(root / "calibration-schedule.csv", cells(CALIBRATION))
    return root


def main():
    from analysis.batches import freeze

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed bidirectional analysis")
    parser.add_argument("--workers", type=int, default=9)
    parser.add_argument("--collect", choices=("calibrate", "test"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        seeds = CALIBRATION if args.collect == "calibrate" else SEEDS
        if args.collect == "test" and not (args.directory / "plans.csv").is_file():
            raise ValueError("freeze the target plans before testing")
        collect_runs(args.directory, seeds, args.collect, traffic_factory=BatchTraffic)
        return
    root = setup(args.directory)
    cmd = ["sudo", sys.executable, "-B", "-m", "experiments.batches", root, "--collect"]
    subprocess.run([*cmd, "calibrate"], check=True)
    tune(root, root, args.workers, seeds=CALIBRATION)
    freeze(root)
    subprocess.run([*cmd, "test"], check=True)


if __name__ == "__main__":
    main()
