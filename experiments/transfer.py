"""Run frozen T1 policies at different bottleneck rates and traffic mixes."""

import argparse
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

import yaml

from analysis.compare import write_csv
from analysis.recovery import load_selection
from control.generate_p4_params import ROOT
from experiments.stress import KINDS, Traffic
from experiments.workload import SERVICE_PPS, collect

RATES = (500, 1000, 2000)
TEST_SEEDS = tuple(range(91, 99))
# Counts of high-target background, reversal and oscillation episodes.
MIXES = {"balanced": (2, 2, 2), "growth": (4, 1, 1), "turns": (0, 3, 3)}


class Episode(NamedTuple):
    kind: str
    first_seq: int
    count: int
    target: int
    background_pps: int
    buildup_ms: float
    service_pps: int


class MixedTraffic(Traffic):
    """Reuse offered packet counts and scale all intervals, including drain time."""

    def __init__(self, mix, seed, rate):
        rng = random.Random(seed)
        targets = [rng.randint(105, 110) for _ in range(6)] + [rng.randint(86, 89) for _ in KINDS]
        order = list(range(len(targets)))
        rng.shuffle(order)
        types = [kind for kind, count in zip(KINDS, MIXES[mix], strict=True) for _ in range(count)]
        # Keep the slots of unchanged shapes paired across mixes.
        types.extend(KINDS)
        self.trains = []
        self.arrivals = []
        start = 0
        scale = SERVICE_PPS / rate
        for slot in order:
            kind, target = types[slot], targets[slot]
            jitter = random.Random(f"transfer-{seed}-{slot}")
            background = rng.choice((200, 250, 300, 350, 400))
            buildup = rng.choice((60, 90, 150, 210, 270))
            first = len(self.arrivals) + 1
            start = self.add_episode(jitter, start, kind, target, buildup, background, scale)
            count = len(self.arrivals) + 1 - first
            self.trains.append(
                Episode(
                    kind, first, count, target, round(background / scale), buildup * scale, rate
                )
            )


def schedule(seeds=TEST_SEEDS, mixes=MIXES):
    for seed in seeds:
        cells = [(rate, mix) for rate in RATES for mix in mixes]
        random.Random(f"order-{seed}").shuffle(cells)
        for rate, mix in cells:
            yield {"seed": seed, "rate": rate, "mix": mix}


def prepare(source, root):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    chosen = load_selection(source, cfg)
    if (1.0, "levelgated") not in chosen:
        raise ValueError("the 1% static control is missing from the source run")
    for filename in ("config.yaml", "selection.csv"):
        shutil.copyfile(source / filename, root / filename)
    write_csv(root / "schedule.csv", schedule())
    for rate in RATES:
        for mix in MIXES:
            (root / str(rate) / mix).mkdir(parents=True)
    subprocess.run(
        ["bash", ROOT / "scripts/build.sh", "--observe", root / "config.yaml", root / "pipeline"],
        check=True,
    )


def collect_runs(root, cells=None, *, per_rate=False, split="test"):
    for cell in schedule() if cells is None else cells:
        rate, mix, seed = cell["rate"], cell["mix"], cell["seed"]
        build = root / str(rate) if per_rate else root
        cfg = yaml.safe_load((build / "config.yaml").read_text())
        directory = root / str(rate) / mix / f"{split}-{seed}"
        traffic = MixedTraffic(mix, seed, rate)
        for attempt in range(2):
            print(directory, flush=True)
            try:
                collect(directory, cfg, seed, build / "pipeline", traffic=traffic, service_pps=rate)
                break
            except subprocess.TimeoutExpired as exc:
                if attempt or "tcpdump" not in exc.cmd:
                    raise
                print("Incomplete receiver capture, repeating the same schedule", flush=True)
                directory.rename(directory.with_name(f"failed-{directory.name}"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="recovery run containing frozen selections")
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory)
        return
    root = Path(tempfile.mkdtemp(prefix="transfer-", dir=ROOT / "build"))
    print(f"Transfer experiment in {root}", flush=True)
    prepare(args.directory, root)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.transfer", "--collect", root], check=True
    )


if __name__ == "__main__":
    main()
