"""Select reporting policies for each lookback and score them across lookbacks."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.baselines import WORKLOADS, aggregate, grid
from analysis.compare import write_csv
from analysis.floor import load_plans, window_scores
from analysis.frontier import FAMILIES, Point, frontier, weights
from analysis.generalization import score_plans
from analysis.replay import load_trace
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

LOOKBACKS = (50, 25, 10)
CAP = 1.0


def candidates(cfg):
    return (p for p in grid(cfg) if p.name in FAMILIES)


def calibration(source, rate, seed, grid_factory=candidates):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    trace = load_trace(source / str(rate) / f"calibrate-{seed}")
    scores = list(window_scores(trace, cfg, rate, grid_factory(cfg), LOOKBACKS))
    print(f"{rate} seed {seed}: {len(scores)} policies", flush=True)
    return scores


def average_runs(rate, runs):
    """Average event means within runs, then give each tuning seed equal weight."""
    for scores in zip(*runs, strict=True):
        if any(s[0] != scores[0][0] for s in scores):
            raise ValueError("inconsistent policy order across tuning runs")
        yield {
            "service_pps": rate,
            "policy": scores[0][0],
            "cost": fmean(s[2] for s in scores),
            **{f"mae{ms}": fmean(s[1][ms] for s in scores) for ms in LOOKBACKS},
        }


def tune(root, sources, workers, *, grid_factory=candidates):
    with ProcessPoolExecutor(workers) as pool:
        jobs = {
            (name, rate): [
                pool.submit(calibration, path, rate, s, grid_factory) for s in WORKLOADS[name][0]
            ]
            for name, path in sources.items()
            for rate in RATES
        }
        for name in sources:
            folder = root / name
            folder.mkdir()
            write_csv(
                folder / "tuning.csv",
                (
                    row
                    for rate in RATES
                    for row in average_runs(rate, [j.result() for j in jobs[name, rate]])
                ),
            )


def objectives(folder):
    points = defaultdict(list)
    with (folder / "tuning.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            policy = row["policy"]
            family = policy.split("-")[0]
            for ms in LOOKBACKS:
                points[int(row["service_pps"]), ms, family].append(
                    Point(float(row["cost"]), float(row[f"mae{ms}"]), policy)
                )
    return points


def specialist_ties(scores, rate, family, ms):
    """Order exact minima by the other query's error, then overhead and label."""
    other = {50: 10, 10: 50}[ms]
    secondary = {p.label: p.mae for p in scores[rate, other, family]}
    eligible = [p for p in scores[rate, ms, family] if p.cost <= CAP]
    best = min(p.mae for p in eligible)
    return sorted(
        (p for p in eligible if p.mae == best),
        key=lambda p: (secondary[p.label], p.cost, p.label),
    )


def add_penalties(rows):
    """Compare a plan to tuning for the scored window on the same seed and pattern."""
    by_plan = {
        (r["plan"], r["family"], r["seed"], r["kind"], r["service_pps"]): r for r in rows
    }
    for (plan, *cell), r in by_plan.items():
        mode = plan.split("-")[0].removeprefix("tie")
        for ms in LOOKBACKS:
            reference = by_plan[(f"{mode}-{ms}", *cell)]
            r[f"penalty{ms}"] = r[f"mae{ms}"] - reference[f"mae{ms}"]


def evaluate(root, sources):
    """Score all three evaluation windows without changing a selected policy."""
    scores = {}
    for name, source in sources.items():
        folder = root / name
        cfg = yaml.safe_load((source / "config.yaml").read_text())
        plans = load_plans(folder, cfg, grid_factory=candidates)
        for rate in RATES:
            (folder / str(rate)).mkdir(exist_ok=True)
        _, seeds, kinds = WORKLOADS[name]
        rows = score_plans(folder, cfg, plans, seeds, kinds, source)
        add_penalties(rows)
        write_csv(folder / "seeds.csv", rows)
        scores[name] = rows
    means, gaps = aggregate(
        scores, extra_metrics=["mae25", "mae10", "penalty50", "penalty25", "penalty10"]
    )
    write_csv(root / "summary.csv", means)
    write_csv(root / "differences.csv", gaps)


def choose(points):
    """Use one common target for both policies and all objectives at a given rate."""
    curves = {key: frontier(values) for key, values in points.items()}
    target = min(CAP, *(curve[-1].cost for curve in curves.values()))
    if any(curve[0].cost > target for curve in curves.values()):
        raise ValueError("no common tuning budget within the cap")
    for (ms, family), curve in curves.items():
        capped = min(CAP, curve[-1].cost)
        candidates_under_cap = [p for p in points[ms, family] if p.cost <= CAP]
        best = min(candidates_under_cap, key=lambda p: (p.mae, p.cost, p.label))
        plans = [
            ("cap", CAP, weights(curve, capped)),
            ("matched", target, weights(curve, target)),
            ("single", CAP, [(best, 1.0)]),
        ]
        if ms == 10:
            secondary = {p.label: p.mae for p in points[50, family]}
            alt = frontier(points[ms, family], secondary=secondary)
            alt_best = min(
                candidates_under_cap,
                key=lambda p: (p.mae, secondary[p.label], p.cost, p.label),
            )
            plans.append(("tiecap", CAP, weights(alt, min(CAP, alt[-1].cost))))
            plans.append(("tiesingle", CAP, [(alt_best, 1.0)]))
        for mode, bound, choices in plans:
            for p, probability in choices:
                yield {
                    "plan": f"{mode}-{ms}",
                    "family": family,
                    "budget": bound,
                    "policy": p.label,
                    "probability": probability,
                    "tune_cost": p.cost,
                    "tune_mae": p.mae,
                }


def freeze(folder):
    scores = objectives(folder)
    plans = []
    for rate in RATES:
        points = {
            (ms, family): scores[rate, ms, family] for ms in LOOKBACKS for family in FAMILIES
        }
        plans.extend(dict(service_pps=rate, **r) for r in choose(points))
    write_csv(folder / "plans.csv", plans)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("holds", "fanin", "retune", "batches", "hybrid"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="window-tuning-", dir=ROOT / "build"))
    print(root, flush=True)
    tune(
        root, {"holds": args.holds, "fanin": args.fanin, "batches": args.batches}, args.workers
    )
    for name in WORKLOADS:
        freeze(root / name)
    evaluate(root, {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid})


if __name__ == "__main__":
    main()
