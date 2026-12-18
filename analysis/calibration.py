"""Calibrate whole-run mixtures on independent byte measurements."""

import argparse
from collections import defaultdict
from itertools import chain
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.floor import FAMILIES, load_plans
from analysis.frontier import Cost, weights
from analysis.generalization import evaluate_plans
from analysis.replay import load_trace, online_policy, replay
from experiments.transfer import RATES

CALIBRATION = (191, 192, 193)
SEEDS = tuple(range(201, 209))
PAIRS = (("ratelevel", "gated"), ("ratefloor", "floor"), ("gated", "floor"))


def measure_costs(root, seeds):
    """Measure link overhead for existing endpoints without scoring reconstruction."""
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    records = []
    means = {}
    for rate in RATES:
        folder = root / str(rate)
        deployed = yaml.safe_load((folder / "config.yaml").read_text())
        online = online_policy(deployed)
        costs = defaultdict(list)
        policies = sorted(set(chain.from_iterable(plans[rate].values())))
        if online not in policies or deployed != sampler_config(cfg, rate, online):
            raise ValueError(f"{rate}: unexpected online sampler")
        for seed in seeds:
            trace = load_trace(folder / f"calibrate-{seed}")
            for policy in policies:
                run = replay(
                    trace, policy, sampler_config(cfg, rate, policy), verify=policy == online
                )
                overhead = 100 * sum(run.extra_bytes) / trace.original_bytes
                costs[policy].append(overhead)
                records.append(
                    {
                        "service_pps": rate,
                        "seed": seed,
                        "family": policy.name,
                        "policy": policy.label,
                        "cost": overhead,
                    }
                )
        means[rate] = {p: fmean(values) for p, values in costs.items()}
    write_csv(root / "calibration-costs.csv", records)
    return means


def selections(costs, *, nearest=False):
    """Match 1% and both limits, or just the feasible target closest to 1%."""
    ordered = {
        family: sorted(Cost(c, p) for p, c in costs.items() if p.name == family)
        for family in FAMILIES
    }
    low = max(points[0].cost for points in ordered.values())
    high = min(points[-1].cost for points in ordered.values())
    if low > high:
        raise ValueError("no common calibration range")
    if nearest:
        targets = (("matched", min(high, max(low, 1.0))),)
    elif not low <= 1.0 <= high:
        raise ValueError(f"1% outside common calibration range [{low}, {high}]")
    else:
        targets = (("matched", 1.0), ("low", low), ("high", high))
    for plan, target in targets:
        for family, points in ordered.items():
            for point, prob in weights(points, target):
                yield {
                    "plan": plan,
                    "family": family,
                    "target_pct": target,
                    "policy": point.policy.label,
                    "calibration_cost_pct": point.cost,
                    "probability": prob,
                }


def freeze(root, seeds, *, nearest=False):
    costs = measure_costs(root, seeds)
    records = [
        dict(service_pps=rate, **row)
        for rate in RATES
        for row in selections(costs[rate], nearest=nearest)
    ]
    write_csv(root / "frozen.csv", records)


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    frozen = load_plans(root, cfg, "frozen.csv")
    original = load_plans(root, cfg)
    for rate in RATES:
        # Keep the original cap as a reference on exactly the same new test traces.
        for family in FAMILIES:
            key = ("cap-1.0", family)
            frozen[rate][key] = original[rate][key]
    evaluate_plans(root, cfg, frozen, SEEDS, PAIRS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
