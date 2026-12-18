"""Collect synchronized, staggered and two-wave UDP flows on T1."""

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

from analysis.calibration import freeze
from analysis.compare import write_csv
from control.generate_p4_params import ROOT
from experiments.generalization import DRAIN, prepare
from experiments.shapes import cells, collect_runs
from experiments.stress import Traffic

CALIBRATION = (211, 212, 213)
SEEDS = tuple(range(221, 229))
KINDS = ("together", "staggered", "waves")
ACTIVE = 112
SPREAD = 40
GAP = 24
FLOWS = 8


class Episode(NamedTuple):
    kind: str
    first_seq: int
    count: int
    slot: int
    target: int
    service_pps: int
    foreground: int


def flow_sizes(total, rng):
    """Vary flow sizes while giving each group of four half the foreground packets."""
    sizes = []
    base, extra = divmod(total // 2, FLOWS // 2)
    for _ in range(2):
        a, b = rng.randint(1, 4), rng.randint(2, 5)
        group = [base - a, base + a, base - b, base + b + extra]
        rng.shuffle(group)
        sizes.extend(group)
    return sizes


def span(kind, flow):
    if kind == "together":
        return 0, ACTIVE
    if kind == "staggered":
        return flow * SPREAD / (FLOWS - 1), ACTIVE - SPREAD
    if kind == "waves":
        length = (ACTIVE - GAP) // 2
        return (0 if flow < FLOWS // 2 else length + GAP), length
    raise ValueError(f"unknown pattern {kind}")


def arrivals(kind, seed, slot, total):
    rng = random.Random(f"fanin-{seed}-{slot}")
    sizes = flow_sizes(total, rng)
    offsets = [(i + 4 * rng.random(), FLOWS) for i in range(0, ACTIVE + DRAIN, 4)]
    for flow, count in enumerate(sizes):
        start, length = span(kind, flow)
        offsets.append((start, flow))
        offsets.extend((start + (i + rng.random()) * length / count, flow) for i in range(1, count))
    return sorted(offsets)


class FanInTraffic(Traffic):
    flow_count = FLOWS + 1
    kinds = KINDS
    low_total = 168
    schedule = staticmethod(arrivals)

    def __init__(self, seed, rate):
        rng = random.Random(seed)
        totals = [rng.choice((188, 192)) for _ in range(4)] + [self.low_total] * 2
        order = [(k, i) for k in self.kinds for i in range(len(totals))]
        rng.shuffle(order)
        self.arrivals, self.trains = [], []
        for n, (kind, slot) in enumerate(order):
            total = totals[slot]
            offsets = self.schedule(kind, seed, slot, total)
            target = total + ACTIVE // 4 - ACTIVE
            self.trains.append(
                Episode(kind, len(self.arrivals) + 1, len(offsets), slot, target, rate, total)
            )
            start = n * (ACTIVE + DRAIN)
            self.arrivals.extend(((start + t) / rate, flow) for t, flow in offsets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed trajectory calibration")
    parser.add_argument("--collect", choices=("calibrate", "test"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        seeds = CALIBRATION if args.collect == "calibrate" else SEEDS
        if args.collect == "test" and not (args.directory / "frozen.csv").is_file():
            raise ValueError("freeze the calibration weights before testing")
        collect_runs(args.directory, seeds, args.collect, traffic_factory=FanInTraffic)
        return
    root = Path(tempfile.mkdtemp(prefix="fanin-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(args.directory, root, seeds=SEEDS)
    shutil.copyfile(args.directory / "frozen.csv", root / "transfer.csv")
    write_csv(root / "calibration-schedule.csv", cells(CALIBRATION))
    cmd = ["sudo", sys.executable, "-B", "-m", "experiments.fanin", root, "--collect"]
    subprocess.run([*cmd, "calibrate"], check=True)
    freeze(root, CALIBRATION, nearest=True)
    subprocess.run([*cmd, "test"], check=True)


if __name__ == "__main__":
    main()
