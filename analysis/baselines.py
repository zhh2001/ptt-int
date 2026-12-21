"""Compare five frozen sampling families on paired T1 queue and UDP traces."""

import argparse
import random
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import yaml

from analysis.calibration import CALIBRATION as HOLD_TUNE
from analysis.calibration import SEEDS as HOLD_TEST
from analysis.compare import bootstrap_interval, write_csv
from analysis.floor import load_plans, options, tune, tuning_points
from analysis.frontier import frontier, weights
from analysis.generalization import average, paired_interval, score_plans, write_tables
from analysis.hybrid import SEEDS as BATCH_TEST
from analysis.replay import Policy
from analysis.retune import SEEDS as FAN_TEST
from control.generate_p4_params import ROOT
from experiments.batches import CALIBRATION as BATCH_TUNE
from experiments.batches import KINDS as BATCH_KINDS
from experiments.fanin import CALIBRATION as FAN_TUNE
from experiments.fanin import KINDS as FAN_KINDS
from experiments.generalization import PATTERNS
from experiments.transfer import RATES

WORKLOADS = {
    "holds": (HOLD_TUNE, HOLD_TEST, tuple(PATTERNS)),
    "fanin": (FAN_TUNE, FAN_TEST, tuple(FAN_KINDS)),
    "batches": (BATCH_TUNE, BATCH_TEST, tuple(BATCH_KINDS)),
}
FAMILIES = ("gated", "ratelevel", "delta", "periodic", "reactive")
PAIRS = tuple((name, "gated") for name in FAMILIES[1:])
BUDGETS = (0.90, 0.95, 1.00, 1.05, 1.10)


def grid(cfg):
    for p in options(cfg):
        if p.name in ("gated", "ratelevel"):
            yield p
    for delta in range(1, 33):
        yield Policy("delta", (delta,))
    for period in range(2, 33):
        yield Policy("periodic", (period,))
        yield Policy("reactive", (period,))


def tune_all(root, sources, workers):
    for workload, (seeds, _, _) in WORKLOADS.items():
        folder = root / workload
        folder.mkdir()
        print(workload, flush=True)
        tune(sources[workload], folder, workers, seeds=seeds, grid_factory=grid)


def selections(points, budget):
    """Minimize tuning error at an exact expected cost and under a single-policy cap."""
    yield "mixture", weights(frontier(points), budget)
    feasible = (p for p in points if p.cost <= budget)
    yield "single", [(min(feasible, key=lambda p: (p.mae, p.cost, p.label)), 1.0)]


def freeze(folder):
    scores = tuning_points(folder)
    rows = []
    for rate in RATES:
        for family in FAMILIES:
            for budget in BUDGETS:
                for mode, chosen in selections(scores[rate, family], budget):
                    for point, probability in chosen:
                        rows.append(
                            {
                                "service_pps": rate,
                                "plan": f"{mode}-{budget:.2f}",
                                "family": family,
                                "policy": point.label,
                                "probability": probability,
                                "tune_cost": point.cost,
                                "tune_mae": point.mae,
                            }
                        )
    write_csv(folder / "plans.csv", rows)


def evaluate(folder, source, seeds, kinds):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    plans = load_plans(folder, cfg, grid_factory=grid)
    for rate in RATES:
        (folder / str(rate)).mkdir(exist_ok=True)
    scores = score_plans(folder, cfg, plans, seeds, kinds, source)
    write_tables(folder, scores, seeds, PAIRS, kinds)
    return scores


def aggregate(scores, *, reference_family="gated", extra_metrics=None, test_seeds=None):
    """Weight workloads equally, keeping rates and patterns together within each seed."""
    data = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    rng = random.Random(2027)
    draws = {}
    for workload, rows in scores.items():
        seeds = WORKLOADS[workload][1] if test_seeds is None else test_seeds[workload]
        draws[workload] = [rng.choices(seeds, k=len(seeds)) for _ in range(5000)]
        for r in rows:
            if r["service_pps"] == "all":
                data[r["plan"], r["family"]][workload][r["seed"]].append(r)
    means, gaps = [], []
    for (plan, family), groups in data.items():
        keys = {"plan": plan, "family": family}
        per_workload = [
            average([average(rows) for rows in seeds.values()])
            for seeds in groups.values()
        ]
        means.append(dict(**keys, **average(per_workload)))
        if family == reference_family:
            continue
        reference = data[plan, reference_family]
        metrics = ["mae50", "cost"]
        if extra_metrics is not None:
            metrics.extend(extra_metrics)
        elif family == "ratelevel" and plan.endswith("-1.00"):
            metrics.extend(["mae25", "mae10"])
        for metric in metrics:
            strata = []
            for workload, samples in draws.items():
                deltas = {
                    seed: fmean(r[metric] for r in rows)
                    - fmean(r[metric] for r in reference[workload][seed])
                    for seed, rows in groups[workload].items()
                }
                if extra_metrics is not None or metric in ("mae25", "mae10"):
                    _, gap, low, high = bootstrap_interval(list(deltas.values()))
                    gaps.append(
                        dict(
                            **keys,
                            workload=workload,
                            metric=metric,
                            difference=gap,
                            lo95=low,
                            hi95=high,
                        )
                    )
                strata.append(
                    [fmean(deltas.values())]
                    + [fmean(deltas[s] for s in draw) for draw in samples]
                )
            estimates = [fmean(group) for group in zip(*strata, strict=True)]
            gaps.append(
                dict(
                    **keys, workload="all", metric=metric, **paired_interval(estimates)
                )
            )
    return means, gaps


def compare(root, tests):
    for workload in WORKLOADS:
        freeze(root / workload)
    results = {}
    for workload, (_, seeds, kinds) in WORKLOADS.items():
        print(f"Testing {workload}", flush=True)
        results[workload] = evaluate(root / workload, tests[workload], seeds, kinds)
    means, gaps = aggregate(results)
    write_csv(root / "summary.csv", means)
    write_csv(root / "differences.csv", gaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--holds", type=Path, required=True, help="controlled calibration and tests"
    )
    parser.add_argument("--fanin", type=Path, required=True, help="fan-in calibration")
    parser.add_argument("--retune", type=Path, required=True, help="fan-in tests")
    parser.add_argument("--batches", type=Path, required=True, help="batch calibration")
    parser.add_argument("--hybrid", type=Path, required=True, help="batch tests")
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="baselines-", dir=ROOT / "build"))
    print(root, flush=True)
    tune_all(
        root,
        {"holds": args.holds, "fanin": args.fanin, "batches": args.batches},
        args.workers,
    )
    compare(root, {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid})


if __name__ == "__main__":
    main()
