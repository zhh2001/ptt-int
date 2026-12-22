"""Measure how tuning samples affect the revised single-setting policies on fixed traces."""

import argparse
import csv
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations, product
from math import fsum
from pathlib import Path
from statistics import fmean

import yaml

from analysis.baselines import WORKLOADS
from analysis.compare import write_csv
from analysis.gap_model import group
from analysis.immediate import variants
from analysis.joint import SEEDS as POOL
from analysis.joint import assignments, loss
from analysis.replay import load_trace
from analysis.specialist_ties import CELL, collect
from analysis.tuning_sensitivity import (
    SHARES,
    pool_rates,
    read_seed,
    summarize,
    write_seed_scores,
)
from analysis.window_tuning import CAP, average_runs
from control.generate_p4_params import ROOT
from experiments.immediate import FAMILIES, RATES, SEEDS

MODES = ("both", "cost_only", "error_only")
COUNTS = ("over", "prompt_over", "instant_over")


def score_seed(path, rate, output):
    """Use the event-weighted calibration objective and the two-link overhead."""
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    grid = (p for p in variants(cfg) if p.name in FAMILIES)
    write_seed_scores(load_trace(path), cfg, rate, grid, output)


def select_subset(rate, runs, original):
    """Cross calibration samples without using the test traces to choose settings."""
    best = {}
    for row in average_runs(rate, runs):
        label = row["policy"]
        family = label.split("-")[0]
        base = original[label]
        for mode in MODES:
            cost = base["cost"] if mode == "error_only" else row["cost"]
            if cost > CAP:
                continue
            errors = base if mode == "cost_only" else row
            for share in SHARES:
                key = mode, family, share
                score = loss(errors["mae50"], errors["mae10"], share)
                candidate = (score, cost, label)
                if key not in best or candidate < best[key]:
                    best[key] = candidate
    for mode, family, share in product(MODES, FAMILIES, SHARES):
        if (mode, family, share) not in best:
            raise ValueError(f"no setting within cap for {family} at {rate} in {mode}")
        score, cost, label = best[mode, family, share]
        yield {
            "mode": mode,
            "family": family,
            "plan": f"single-{share}",
            "policy": label,
            "tune_cost": cost,
            "tune_mae": score,
        }


def original_plans(runs, name):
    """Read the frozen settings selected before the paired deployments."""
    with (runs / name / "plans.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            if r["family"] in FAMILIES and r["plan"].startswith("single-"):
                yield {
                    "workload": name,
                    "service_pps": int(r["service_pps"]),
                    "subset": "original",
                    "family": r["family"],
                    "plan": r["plan"],
                    "policy": r["policy"],
                    "tune_cost": float(r["tune_cost"]),
                    "tune_mae": float(r["tune_mae"]),
                }


def trace_metrics(traces):
    """Every selected setting sees both deployments of every test seed in its cell."""
    cells = {}
    for (name, rate, policy), data in group(traces, *CELL, "policy").items():
        keys = {(r["seed"], r["deployed"]) for r in data}
        expected = {(s, f) for s in SEEDS[name] for f in FAMILIES}
        if keys != expected or len(data) != len(expected):
            raise ValueError(f"incomplete paired traces for {name}/{rate}/{policy}")
        cells[name, rate, policy] = {
            **{k: fmean(r[k] for r in data) for k in ("mae50", "mae10", "cost")},
            "over": sum(r["cost"] > CAP for r in data),
        }
    return cells


def tune_cell(output, tuning, name, rate):
    with (tuning / name / "tuning.csv").open(newline="") as stream:
        original = {
            row["policy"]: {k: float(row[k]) for k in ("cost", "mae50", "mae10")}
            for row in csv.DictReader(stream)
            if int(row["service_pps"]) == rate
        }
    folder = output / name / str(rate)
    scores = {seed: read_seed(folder / f"seed-{seed}.csv") for seed in POOL[name]}
    plans = []
    for triple in combinations(scores, len(WORKLOADS[name][0])):
        label = "-".join(map(str, triple))
        for setting in select_subset(rate, [scores[s] for s in triple], original):
            plans.append(dict(workload=name, service_pps=rate, subset=label, **setting))
    return plans


def score_pool(joint, output, workers):
    schedule = assignments(joint)
    for name, seeds in POOL.items():
        if set(seeds).intersection(SEEDS[name]):
            raise ValueError(f"overlapping tuning and test seeds for {name}")
    with ProcessPoolExecutor(workers) as pool:
        jobs = []
        for (name, rate, deployed), seeds in schedule.items():
            folder = output / name / str(rate)
            folder.mkdir(parents=True, exist_ok=True)
            for seed in seeds:
                path = joint / "runs" / name / str(rate) / deployed / f"test-{seed}"
                jobs.append(pool.submit(score_seed, path, rate, folder / f"seed-{seed}.csv"))
        for job in jobs:
            job.result()


def freeze(tuning, runs, output, workers):
    with ProcessPoolExecutor(workers) as pool:
        jobs = [pool.submit(tune_cell, output, tuning, w, r) for w, r in product(SEEDS, RATES)]
        plans = [row for job in jobs for row in job.result()]
    plans.extend(
        dict(r, mode=mode)
        for name in SEEDS
        for r in original_plans(runs, name)
        for mode in MODES
    )
    write_csv(output / "plans.csv", plans)
    return plans


def evaluation_choices(plans):
    """Verify the policy deployed in each run while also replaying the new selections."""
    original = {
        (r["workload"], r["service_pps"], r["family"]): r["policy"]
        for r in plans
        if r["subset"] == "original" and r["plan"] == "single-50"
    }
    return [
        dict(r, joint=original[r["workload"], r["service_pps"], r["family"]]) for r in plans
    ]


def subset_scores(plans, metrics):
    for (name, rate, subset, mode), rows in group(plans, *CELL, "subset", "mode").items():
        selected = {(r["family"], r["plan"]): metrics[name, rate, r["policy"]] for r in rows}
        row = {"workload": name, "service_pps": rate, "subset": subset, "mode": mode}
        fields = {}
        for family in FAMILIES:
            long, joint, short = (selected[family, f"single-{share}"] for share in SHARES)
            # Test means weight the two traces of each pair equally.
            shared = (joint["mae50"] + joint["mae10"]) / 2
            separate = (long["mae50"] + short["mae10"]) / 2
            fields[family] = dict(
                joint,
                joint=shared,
                separate=separate,
                extra=shared - separate,
                specialist50=long["mae50"],
                specialist10=short["mae10"],
                specialist_cost50=long["cost"],
                specialist_cost10=short["cost"],
            )
            row.update({f"{family}_{k}": v for k, v in fields[family].items()})
        pred, depth = FAMILIES
        for k in fields[pred]:
            row[k] = fields[depth][k] - fields[pred][k]
        yield row


def rankings(rows):
    """Pair the same three family choices across both one-factor checks and the full search."""
    rates = [r for r in rows if r["service_pps"] == "all" and r["subset"] != "original"]
    options = {name: [] for name in SEEDS}
    for (name, _), entries in group(rates, "workload", "subset").items():
        gaps = {r["mode"]: r["joint"] for r in entries}
        options[name].append(tuple(gaps[m] for m in MODES))

    def winner(gap):
        if gap == 0:
            return "tie"
        return "prompt" if gap > 0 else "instant"

    counts = Counter(
        tuple(winner(fsum(values)) for values in zip(*selection, strict=True))
        for selection in product(*options.values())
    )
    for results, count in sorted(counts.items()):
        yield dict(zip(MODES, results, strict=True), combinations=count)


def evaluate(runs, output, plans, workers):
    traces = collect(runs, evaluation_choices(plans), workers)
    write_csv(output / "traces.csv", traces)
    rows = list(subset_scores(plans, trace_metrics(traces)))
    rows.extend(list(pool_rates(rows, totals=COUNTS)))
    write_csv(output / "subsets.csv", rows)
    write_csv(output / "rankings.csv", rankings(rows))
    write_csv(output / "summary.csv", summarize(rows, modes=MODES, totals=COUNTS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuning", type=Path, help="original per-family tuning scores")
    parser.add_argument("joint", type=Path, help="joint query experiment with schedule.csv")
    parser.add_argument("deployment", type=Path, help="paired deployment with runs/")
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    runs = args.deployment / "runs"
    score_pool(args.joint, args.output, args.workers)
    plans = freeze(args.tuning, runs, args.output, args.workers)
    evaluate(runs, args.output, plans, args.workers)


if __name__ == "__main__":
    main()
