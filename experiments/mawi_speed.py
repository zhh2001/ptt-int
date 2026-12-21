"""Replay each previously dilated MAWI segment at three nearby speeds on T1."""

import argparse
import csv
import random
import shutil
from functools import partial
from pathlib import Path
from typing import NamedTuple

from analysis.compare import write_csv
from analysis.window_tuning import candidates
from experiments.mawi import SIZE, TEST, peak, segments
from experiments.online import deploy, prepare
from experiments.stress import Traffic
from experiments.transfer import RATES

FACTORS = {"fast": 0.96, "reference": 1.00, "slow": 1.04}
DRAIN = 400


def read_segments(path):
    times = list(map(int, path.read_text().splitlines()))
    return {
        i: (train, offsets)
        for i, (train, offsets) in enumerate(segments(times), 1)
        if train.dilation > 1
    }


def orders(ids):
    """Rotate the three positions across rates and balance reverse orders in pairs."""
    rng = random.Random(2027)
    ids = list(ids)
    rng.shuffle(ids)
    for j, (date, segment) in enumerate(ids):
        if j % 2 == 0:
            speeds = rng.sample(list(FACTORS), len(FACTORS))
        else:
            speeds.reverse()
        for i, rate in enumerate(rng.sample(RATES, len(RATES))):
            for pos, kind in enumerate(speeds[i:] + speeds[:i], 1):
                yield {
                    "date": date,
                    "service_pps": rate,
                    "segment": segment,
                    "position": pos,
                    "kind": kind,
                    "interval_factor": FACTORS[kind],
                }


class Trial(NamedTuple):
    kind: str
    first_seq: int
    count: int
    segment: int
    position: int
    dilation: float
    interval_factor: float
    ideal_peak: float


class SpeedTraffic(Traffic):
    flow_count = 1

    def __init__(self, seed, rate, *, root):
        source = read_segments(root / f"{seed}.txt")
        self.trains, self.arrivals = [], []
        start = 0.0
        with (root / "orders.csv").open(newline="") as stream:
            for row in csv.DictReader(stream):
                if (int(row["date"]), int(row["service_pps"])) != (seed, rate):
                    continue
                segment = int(row["segment"])
                train, offsets = source[segment]
                factor = float(row["interval_factor"])
                self.trains.append(
                    Trial(
                        row["kind"],
                        len(self.arrivals) + 1,
                        SIZE,
                        segment,
                        int(row["position"]),
                        train.dilation,
                        factor,
                        peak(offsets, factor),
                    )
                )
                self.arrivals.extend(((start + t * factor) / rate, 0) for t in offsets)
                start += offsets[-1] * factor + DRAIN


def freeze(source, root):
    """Use the original test dates, active single settings, and whole-run mixtures."""
    root.mkdir()
    (root / "mawi").mkdir()
    for file in ("config.yaml", "mawi/plans.csv"):
        shutil.copyfile(source / file, root / file)
    ids = []
    for date in TEST:
        path = root / f"{date}.txt"
        shutil.copyfile(source / path.name, path)
        ids.extend((date, segment) for segment in read_segments(path))
    write_csv(root / "orders.csv", orders(ids))
    with (source / "schedule.csv").open(newline="") as stream:
        prepare(
            root,
            root,
            traffic={"mawi": SpeedTraffic},
            rates=RATES,
            plan="single-50",
            runs=csv.DictReader(stream),
            grid_factory=candidates,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    stage = parser.add_mutually_exclusive_group(required=True)
    stage.add_argument("--prepare", type=Path, metavar="MAWI_RUN")
    stage.add_argument("--collect", action="store_true")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.prepare:
        freeze(args.prepare, root)
    else:
        deploy(root, traffic={"mawi": partial(SpeedTraffic, root=root)})


if __name__ == "__main__":
    main()
