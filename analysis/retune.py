"""Choose and evaluate independently optimized fan-in samplers."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import yaml

from analysis.calibration import PAIRS
from analysis.compare import bootstrap_interval, write_csv
from analysis.fanin import contributions
from analysis.floor import FAMILIES, load_plans, tuning_points
from analysis.frontier import frontier, weights
from analysis.generalization import evaluate_plans
from analysis.replay import online_policy
from experiments.fanin import KINDS
from experiments.transfer import RATES

SEEDS = tuple(range(231, 239))


def selections(points, prior_budget):
    """Minimize mean MAE under the same cost target with and without mixing."""
    curves = {f: frontier(points[f]) for f in FAMILIES}
    low = max(curve[0].cost for curve in curves.values())
    high = min(curve[-1].cost for curve in curves.values())
    if low > high:
        raise ValueError(f"no shared efficient range: {low} > {high}")
    target = min(high, max(1.0, low))
    for family, curve in curves.items():
        yield "matched", family, target, weights(curve, target)
        # A deterministic winner can lie above a segment of the convex envelope.
        feasible = (p for p in points[family] if p.cost <= target)
        best = min(feasible, key=lambda p: (p.mae, p.cost, p.label))
        yield "single", family, target, [(best, 1.0)]
        yield "prior-budget", family, prior_budget, weights(curve, prior_budget)


def freeze(root):
    grid = tuning_points(root)
    with (root / "cost-only.csv").open(newline="") as stream:
        targets = defaultdict(set)
        for row in csv.DictReader(stream):
            targets[int(row["service_pps"])].add(float(row["target_pct"]))
    rows = []
    for rate in RATES:
        points = {family: grid[rate, family] for family in FAMILIES}
        (prior_budget,) = targets[rate]
        for plan, family, target, pair in selections(points, prior_budget):
            for point, probability in pair:
                rows.append(
                    {
                        "service_pps": rate,
                        "plan": plan,
                        "family": family,
                        "target_pct": target,
                        "policy": point.label,
                        "probability": probability,
                        "tune_cost": point.cost,
                        "tune_mae": point.mae,
                    }
                )
    write_csv(root / "plans.csv", rows)
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    return {rate: next(iter(plans[rate]["single", "gated"])) for rate in RATES}


def retuning_gains(rows):
    """Compare old and retuned plans at the previous calibration target."""
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["plan"] in ("cost-only", "prior-budget"):
            groups[row["service_pps"], row["family"]][row["seed"], row["plan"]].append(row)
    for (rate, family), runs in groups.items():
        for field in ("mae50", "cost"):
            deltas = []
            for seed in SEEDS:
                old, new = (
                    fmean(r[field] for r in runs[seed, plan])
                    for plan in ("cost-only", "prior-budget")
                )
                deltas.append(old - new)
            _, delta, lo, hi = bootstrap_interval(deltas)
            yield {
                "service_pps": rate,
                "family": family,
                "metric": field,
                "difference": delta,
                "lo95": lo,
                "hi95": hi,
            }


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    original = load_plans(root, cfg, "cost-only.csv")
    for rate in RATES:
        deployed = yaml.safe_load((root / str(rate) / "config.yaml").read_text())
        if plans[rate]["single", "gated"] != {online_policy(deployed): 1.0}:
            raise ValueError(f"{rate}: unexpected online configuration")
        for family in FAMILIES:
            plans[rate]["cost-only", family] = original[rate]["matched", family]
    rows = evaluate_plans(root, cfg, plans, SEEDS, PAIRS, kinds=KINDS, reference=None)
    write_csv(root / "contributions.csv", contributions(rows))
    write_csv(root / "retuning.csv", retuning_gains(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
