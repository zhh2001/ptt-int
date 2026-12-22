"""Compare recovery rules and per-departure depth selection on frozen joint-study traces."""

import argparse
import csv
from itertools import product
from pathlib import Path

from analysis.baselines import WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.joint import SEEDS, evaluate, plan_rows
from analysis.replay import Policy
from analysis.window_tuning import candidates, objectives, tune
from experiments.transfer import RATES

SHARES = (0, 50, 100)
VARIANTS = ("epoch", "instant", "prompt")


def variants(cfg):
    for policy in candidates(cfg):
        if policy.name == "gated":
            yield Policy("prompt", policy.args)
        else:
            yield Policy("epoch", policy.args)
            yield Policy("instant", policy.args)


def replay_grid(cfg):
    yield from candidates(cfg)
    yield from variants(cfg)


def selections(scores, original):
    """Keep the original selections and budgets for both epoch-based strategies."""
    targets = {}
    for row in original:
        if int(row["plan"].split("-")[1]) in SHARES:
            if row["plan"] == "matched-50":
                targets[int(row["service_pps"])] = float(row["budget"])
            yield row
    for rate, family in product(RATES, VARIANTS):
        yield from plan_rows(scores, rate, family, targets[rate], SHARES)


def freeze(root, joint):
    for name in WORKLOADS:
        scores = objectives(root / name)
        with (joint / name / "plans.csv").open(newline="") as stream:
            rows = list(selections(scores, csv.DictReader(stream)))
        write_csv(root / name / "plans.csv", rows)


def step_gaps(scores):
    """Pair retuned schedules to compare recovery, update cadence and trigger choice."""
    for before, after in (
        ("ratelevel", "epoch"),
        ("epoch", "instant"),
        ("gated", "prompt"),
        ("epoch", "prompt"),
        ("instant", "prompt"),
    ):
        paired = {
            name: [
                r for r in rows if r["family"] in (before, after) and r["plan"].endswith("-50")
            ]
            for name, rows in scores.items()
        }
        _, gaps = aggregate(
            paired,
            reference_family=after,
            test_seeds=SEEDS,
            extra_metrics=["mae10", "joint", "separate", "extra"],
        )
        for gap in gaps:
            yield dict(reference=after, **gap)


def compare(root, joint, workers):
    freeze(root, joint)
    scores = evaluate(root, workers, source=joint, grid_factory=replay_grid)
    write_csv(root / "steps.csv", step_gaps(scores))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--joint", type=Path, required=True)
    for name in WORKLOADS:
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = args.directory
    root.mkdir(parents=True)
    sources = {name: getattr(args, name) for name in WORKLOADS}
    tune(root, sources, args.workers, grid_factory=variants)
    compare(root, args.joint, args.workers)


if __name__ == "__main__":
    main()
