"""Test frozen telemetry configurations across matched traffic patterns."""

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

from analysis.compare import write_csv
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.shapes import cells, collect_runs
from experiments.stress import Traffic
from experiments.transfer import RATES

SEEDS = tuple(range(181, 189))
PATTERNS = {"continuous": 0, "hold48": 48, "hold72": 72, "hold84": 84}
REFERENCE = "hold72"
HOLD = 48
DRAIN = 260


class Episode(NamedTuple):
    kind: str
    first_seq: int
    count: int
    slot: int
    target: int
    service_pps: int


def phases(kind, target):
    """Pairs of duration in service intervals and nominal queue increment."""
    depth = PATTERNS[kind]
    if not depth:
        return [(target + HOLD, target)]
    remaining = target - depth
    return [(depth, depth), (HOLD, 0), (remaining, remaining)]


def arrivals(kind, target, rng):
    """Pair the secondary flow packet for packet, including the drain period."""
    duration = target + HOLD + DRAIN
    offsets = [(i + rng.random() * 4, True) for i in range(0, duration, 4)]
    start = 0
    for length, change in phases(kind, target):
        count = length + change - length // 4
        offsets.extend((start + i * length / count, False) for i in range(count))
        start += length
    return sorted(offsets)


class PairedTraffic(Traffic):
    def __init__(self, seed, rate):
        rng = random.Random(seed)
        targets = [rng.choice((104, 108)) for _ in range(4)] + [88, 88]
        order = [(kind, slot) for kind in PATTERNS for slot in range(len(targets))]
        rng.shuffle(order)
        self.arrivals, self.trains = [], []
        start = 0
        for kind, slot in order:
            target = targets[slot]
            offsets = arrivals(kind, target, random.Random(f"hold-{seed}-{slot}"))
            self.trains.append(
                Episode(kind, len(self.arrivals) + 1, len(offsets), slot, target, rate)
            )
            self.arrivals.extend(((start + t) / rate, flow) for t, flow in offsets)
            start += target + HOLD + DRAIN


def prepare(source, root, *, seeds=SEEDS):
    for name in ("config.yaml", "plans.csv"):
        shutil.copyfile(source / name, root / name)
    write_csv(root / "schedule.csv", cells(seeds))
    for rate in RATES:
        folder = root / str(rate)
        folder.mkdir()
        shutil.copyfile(source / str(rate) / "config.yaml", folder / "config.yaml")
        build(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed sampling floor experiment")
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory, SEEDS, "test", traffic_factory=PairedTraffic)
        return
    root = Path(tempfile.mkdtemp(prefix="generalization-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(args.directory, root)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.generalization", root, "--collect"],
        check=True,
    )


if __name__ == "__main__":
    main()
