"""Isolate final ascent rate and preceding queue reversals on T1."""

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from itertools import product
from pathlib import Path
from typing import NamedTuple

import yaml

from analysis.compare import write_csv
from analysis.frontier import freeze
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.stress import Traffic
from experiments.transfer import RATES, schedule
from experiments.workload import SERVICE_PPS, collect

SEEDS = tuple(range(151, 159))
CALIBRATION = (161, 162, 163)
SLOPES = (0.5, 1, 2)
CHANGES = {0: (0,) * 6, 1: (-4,) * 3 + (4,) * 3, 3: (-4, 4) * 3}


class Episode(NamedTuple):
    kind: str
    first_seq: int
    count: int
    slope: float
    turns: int
    target: int
    service_pps: int


def phases(slope, turns, target):
    """Lengths in service intervals, changes in packets."""
    yield 144, 72
    for change in CHANGES[turns]:
        yield 8, change
    yield int((target - 72) / slope), target - 72


class ShapeTraffic(Traffic):
    def __init__(self, seed, rate):
        rng = random.Random(seed)
        targets = [rng.choice((106, 108, 110)) for _ in range(2)] + [rng.choice((86, 88))]
        slots = list(product(SLOPES, CHANGES, range(3)))
        rng.shuffle(slots)
        self.arrivals, self.trains = [], []
        scale = SERVICE_PPS / rate
        start = 0
        for slope, turns, slot in slots:
            target = targets[slot]
            jitter = random.Random(f"shape-{seed}-{slot}")
            first = len(self.arrivals) + 1
            for duration, change in phases(slope, turns, target):
                bg = round(duration / 4)
                self.add_phase(jitter, start * scale, duration * scale, duration + change - bg, bg)
                start += duration
            self.add_phase(jitter, start * scale, 260 * scale, 0, 65)
            start += 260
            count = len(self.arrivals) + 1 - first
            self.trains.append(
                Episode(f"{slope}x-{turns}", first, count, slope, turns, target, rate)
            )


def cells(seeds=SEEDS):
    for row in schedule(seeds, ("shapes",)):
        yield {"seed": row["seed"], "rate": row["rate"]}


def prepare(budgets, controls, root):
    freeze(budgets, controls, root)
    write_csv(root / "schedule.csv", cells())
    write_csv(root / "calibration-schedule.csv", cells(CALIBRATION))
    shutil.copyfile(controls / "config.yaml", root / "config.yaml")
    for rate in RATES:
        folder = root / str(rate)
        folder.mkdir()
        shutil.copyfile(controls / str(rate) / "config.yaml", folder / "config.yaml")
        build(folder)


def collect_runs(root, seeds, split, *, traffic_factory=ShapeTraffic):
    for cell in cells(seeds):
        rate, seed = cell["rate"], cell["seed"]
        folder = root / str(rate)
        directory = folder / f"{split}-{seed}"
        cfg = yaml.safe_load((folder / "config.yaml").read_text())
        traffic = traffic_factory(seed, rate)
        for attempt in range(3):
            print(directory, flush=True)
            try:
                collect(
                    directory, cfg, seed, folder / "pipeline", traffic=traffic, service_pps=rate
                )
                break
            except subprocess.TimeoutExpired as exc:
                if attempt == 2 or "tcpdump" not in exc.cmd:
                    raise
                directory.rename(folder / f"failed-{attempt}-{directory.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("budgets", type=Path)
    parser.add_argument("controls", type=Path)
    parser.add_argument("--collect", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.collect, SEEDS, "test")
        collect_runs(args.collect, CALIBRATION, "calibrate")
        return
    root = Path(tempfile.mkdtemp(prefix="shapes-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(args.budgets, args.controls, root)
    subprocess.run(
        [
            "sudo",
            sys.executable,
            "-B",
            "-m",
            "experiments.shapes",
            args.budgets,
            args.controls,
            "--collect",
            root,
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
