"""Collect T1 traces with continuous background traffic and nonmonotone queues."""

import argparse
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import yaml

from analysis.compare import write_csv
from control.generate_p4_params import ROOT
from experiments.confirm import freeze
from experiments.workload import SERVICE_PPS, collect

KINDS = ("background", "reversal", "oscillation")
TRANSFER_CAPS = (0.82, 1.0)
TUNE_SEEDS = (61, 62, 63)
TEST_SEEDS = tuple(range(71, 79))


class Episode(NamedTuple):
    kind: str
    first_seq: int
    count: int
    target: int
    background_pps: int
    buildup_ms: int


def phases(kind, target, buildup_ms):
    """Return duration in ms and intended backlog change for each active phase."""
    if kind == "background":
        return [(buildup_ms, target)]
    if kind == "reversal":
        # Approach the threshold, drain 12 packets, then rise rapidly.
        return [(buildup_ms, 86), (24, -12), (max(6, (target - 74) // 2), target - 74)]
    if kind == "oscillation":
        # Three small excursions leave the queue near 80 before the last climb.
        return [(buildup_ms, 74), *([(8, 8), (12, -6)] * 3), (target - 80, target - 80)]
    raise ValueError(f"unknown workload {kind}")


class Traffic:
    """Merge a paced flow and a second UDP flow with random packet times."""

    def __init__(self, kind, seed):
        rng = random.Random(seed)
        jitter = random.Random(f"background-{seed}")
        self.trains = []
        self.arrivals = []
        targets = [rng.randint(105, 110) for _ in range(4)] + [
            rng.randint(86, 89) for _ in range(2)
        ]
        rng.shuffle(targets)
        start = 0
        for target in targets:
            first = len(self.arrivals) + 1
            background = rng.choice((200, 250, 300, 350, 400))
            buildup = rng.choice((60, 90, 150, 210, 270))
            start = self.add_episode(jitter, start, kind, target, buildup, background)
            count = len(self.arrivals) + 1 - first
            self.trains.append(Episode(kind, first, count, target, background, buildup))

    def add_episode(self, jitter, start, kind, target, buildup, background, scale=1):
        """Specify phases in reference milliseconds, then scale only the packet times."""
        for duration, change in phases(kind, target, buildup):
            total = round(duration * SERVICE_PPS / 1000) + change
            bg = round(duration * background / 1000)
            self.add_phase(jitter, start * scale, duration * scale, total - bg, bg)
            start += duration
        # Keep the second flow active between episodes.
        self.add_phase(jitter, start * scale, 260 * scale, 0, round(260 * background / 1000))
        return start + 260

    def add_phase(self, rng, start, duration, foreground, background):
        times = [(i / foreground, False) for i in range(foreground)]
        times.extend((rng.random(), True) for _ in range(background))
        for fraction, is_background in sorted(times):
            self.arrivals.append(((start + duration * fraction) / 1000, is_background))

    def send(self, tx, background, dst):
        start = time.monotonic()
        for seq, (offset, secondary) in enumerate(self.arrivals, 1):
            delay = start + offset - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            sock = background if secondary else tx
            sock.sendto(seq.to_bytes(4, "big") + bytes(256), dst)


def collect_runs(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    for split, seeds in (("tune", TUNE_SEEDS), ("test", TEST_SEEDS)):
        for seed in seeds:
            for kind in KINDS:
                directory = root / kind / f"{split}-{seed}"
                print(directory, flush=True)
                collect(directory, cfg, seed, root / "pipeline", traffic=Traffic(kind, seed))


def require_pairs(chosen):
    for cap in TRANSFER_CAPS:
        if any((cap, family) not in chosen for family in ("asym", "levelasym")):
            raise ValueError(f"source lacks a predictive or static selection at {cap}%")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="source ablation directory")
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory)
        return
    cfg, chosen = freeze(args.directory)
    require_pairs(chosen)
    root = Path(tempfile.mkdtemp(prefix="stress-", dir=ROOT / "build"))
    print(f"Stress comparison in {root}", flush=True)
    (root / "config.yaml").write_text(yaml.safe_dump(cfg))
    for kind in KINDS:
        (root / kind).mkdir()
    write_csv(
        root / "transfer.csv",
        ({"budget_pct": cap, "policy": p.label} for (cap, _), p in chosen.items()),
    )
    subprocess.run(
        ["bash", ROOT / "scripts/build.sh", "--observe", root / "config.yaml", root / "pipeline"],
        check=True,
    )
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.stress", "--collect", root], check=True
    )


if __name__ == "__main__":
    main()
