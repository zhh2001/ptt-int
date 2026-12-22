"""Vary three-seed tuning sets while holding the joint experiment's test traces fixed."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations, product
from pathlib import Path
from statistics import fmean, median

import yaml

from analysis.applicability import frozen_runs
from analysis.baselines import WORKLOADS
from analysis.compare import write_csv
from analysis.floor import window_scores
from analysis.frontier import FAMILIES, Point
from analysis.generalization import average
from analysis.joint import SEEDS, assignments, loss, selections
from analysis.reconstruction import measure_events
from analysis.replay import load_trace
from analysis.shapes import expectation
from analysis.window_tuning import LOOKBACKS, average_runs, candidates
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

MODES = ("matched", "cap", "single")
SHARES = (0, 50, 100)


def tuning_sets(workload):
    original, pool, _ = WORKLOADS[workload]
    if set(pool) & set(SEEDS[workload]):
        raise ValueError("tuning and test seeds overlap")
    return combinations(pool, len(original))


def score_seed(source, folder, rate, seed):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    trace = load_trace(source / str(rate) / f"test-{seed}")
    write_seed_scores(trace, cfg, rate, candidates(cfg), folder / f"seed-{seed}.csv")
    print(f"Scored tuning seed {seed} at {rate}", flush=True)


def write_seed_scores(trace, cfg, rate, policies, path):
    """Store one event-weighted calibration score per setting on a single trace."""
    scores = window_scores(trace, cfg, rate, policies, LOOKBACKS)
    write_csv(
        path,
        (
            dict(policy=p, cost=b, **{f"mae{ms}": m[ms] for ms in LOOKBACKS})
            for p, m, b in scores
        ),
    )


def read_seed(path):
    with path.open(newline="") as stream:
        return [
            (r["policy"], {ms: float(r[f"mae{ms}"]) for ms in LOOKBACKS}, float(r["cost"]))
            for r in csv.DictReader(stream)
        ]


def select_subset(rate, runs):
    """Recompute the six-curve common cost before selecting both endpoints and the midpoint."""
    scores = defaultdict(list)
    for row in average_runs(rate, runs):
        policy = row["policy"]
        family = policy.split("-")[0]
        for ms in LOOKBACKS:
            scores[rate, ms, family].append(Point(row["cost"], row[f"mae{ms}"], policy))
    yield from selections(scores, rates=(rate,), shares=SHARES)


def freeze_cell(folder, workload, rate):
    runs = {s: read_seed(folder / f"seed-{s}.csv") for s in WORKLOADS[workload][1]}
    write_csv(
        folder / "plans.csv",
        (
            dict(subset="-".join(map(str, seeds)), **row)
            for seeds in tuning_sets(workload)
            for row in select_subset(rate, [runs[s] for s in seeds])
        ),
    )
    print(f"Selected {workload} at {rate}", flush=True)


def freeze(sources, output, workers):
    cells = {}
    with ProcessPoolExecutor(workers) as pool:
        tasks = []
        for name, rate in product(WORKLOADS, RATES):
            folder = output / name / str(rate)
            folder.mkdir(parents=True)
            cells[name, rate] = folder
            for seed in WORKLOADS[name][1]:
                tasks.append(pool.submit(score_seed, sources[name], folder, rate, seed))
        for task in tasks:
            task.result()
        jobs = [pool.submit(freeze_cell, path, *key) for key, path in cells.items()]
        for job in jobs:
            job.result()


def load_choices(folder, joint, rate, cfg):
    """Keep the original selection separate from the alternative tuning sets."""
    policies = {p.label: p for p in candidates(cfg)}
    choices = defaultdict(dict)
    budgets = {}
    for path in (folder / "plans.csv", joint / "plans.csv"):
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                mode, share = row["plan"].split("-")
                if int(row["service_pps"]) != rate or int(share) not in SHARES:
                    continue
                subset = row.get("subset", "original")
                key = subset, mode, row["family"], int(share)
                choices[key][policies[row["policy"]]] = float(row["probability"])
                budgets[subset, mode] = float(row["budget"])
    return choices, budgets


def score_test(run, kinds, queue, original_bytes, patterns):
    """Weight crossings within each pattern, then give the patterns equal weight."""
    errors = defaultdict(list)
    for crossing, ms, event in measure_events(
        run.points, queue, (50, 10), include_same_us=True
    ):
        if not event.points or event.points != event.covered_points:
            raise ValueError("incomplete test window")
        errors[kinds[crossing.port_seq - 1], ms].append(event.mae_packets)
    return dict(
        cost=100 * sum(run.extra_bytes) / original_bytes,
        events=sum(len(errors[k, 50]) for k in patterns),
        **{f"mae{ms}": fmean(fmean(errors[k, ms]) for k in patterns) for ms in (50, 10)},
    )


def paired_scores(choices, budgets, metrics):
    for (subset, mode), budget in budgets.items():
        row = {"subset": subset, "mode": mode, "budget": budget}
        scores = {}
        for family in FAMILIES:
            long, shared, short = [
                expectation(metrics, choices[subset, mode, family, w]) for w in SHARES
            ]
            joint = loss(shared["mae50"], shared["mae10"], 50)
            separate = loss(long["mae50"], short["mae10"], 50)
            scores[family] = {
                "mae50": shared["mae50"],
                "mae10": shared["mae10"],
                "joint": joint,
                "separate": separate,
                "extra": joint - separate,
                "cost": shared["cost"],
                "separate_cost": (long["cost"] + short["cost"]) / 2,
            }
            row.update({f"{family}_{k}": v for k, v in scores[family].items()})
        for key, value in scores["gated"].items():
            row[key] = scores["ratelevel"][key] - value
        yield row


def replay_cell(output, source, workload, rate, schedule):
    folder = output / workload / str(rate)
    joint = source / workload
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    choices, budgets = load_choices(folder, joint, rate, cfg)
    results = defaultdict(list)
    for active in FAMILIES:
        for seed in schedule[workload, rate, active]:
            path = joint / str(rate) / active / f"test-{seed}"
            trace, kinds, runs = frozen_runs(path, cfg, rate, choices)
            for policy, run in runs.items():
                values = score_test(
                    run, kinds, cfg["queue"], trace.original_bytes, WORKLOADS[workload][2]
                )
                results[policy].append(dict(seed=seed, **values))
    write_csv(
        folder / "test.csv",
        (dict(policy=p.label, **row) for p, scores in results.items() for row in scores),
    )
    # All selections see the same test runs. Average each complete policy once.
    metrics = {p: average(scores) for p, scores in results.items()}
    print(f"Tested {workload} at {rate}: {len(metrics)} settings", flush=True)
    return [
        dict(workload=workload, service_pps=rate, **r)
        for r in paired_scores(choices, budgets, metrics)
    ]


def pool_rates(rows, *, totals=()):
    groups = defaultdict(list)
    for row in rows:
        groups[row["workload"], row["mode"], row["subset"]].append(row)
    for (workload, mode, subset), group in groups.items():
        if sorted(r["service_pps"] for r in group) != list(RATES):
            raise ValueError("each tuning set must cover all service rates")
        keys = {"workload": workload, "service_pps": "all", "subset": subset, "mode": mode}
        for k in group[0]:
            if k not in keys:
                aggregate = sum if k in totals else fmean
                keys[k] = aggregate(r[k] for r in group)
        yield keys


def distribution(original, values):
    n = len(values)
    negative = sum(x < 0 for x in values)
    positive = sum(x > 0 for x in values)
    return {
        "original": original,
        "combinations": n,
        "minimum": min(values),
        "median": median(values),
        "maximum": max(values),
        "negative": negative,
        "tied": n - negative - positive,
        "positive": positive,
    }


def summarize(rows, *, modes=MODES, totals=()):
    """Cross independent workload choices only after averaging rates within a tuning set."""
    groups = defaultdict(dict)
    for row in rows:
        groups[row["mode"], row["service_pps"], row["workload"]][row["subset"]] = row
    for mode, rate in product(modes, (*RATES, "all")):
        strata = [groups[mode, rate, w] for w in WORKLOADS]
        for metric in strata[0]["original"]:
            if metric in ("subset", "mode", "service_pps", "workload"):
                continue
            original = [s["original"][metric] for s in strata]
            values = [[r[metric] for k, r in s.items() if k != "original"] for s in strata]
            key = {"mode": mode, "service_pps": rate, "metric": metric}
            for name, ref, scores in zip(WORKLOADS, original, values, strict=True):
                yield dict(**key, workload=name, **distribution(ref, scores))
            if rate == "all":
                aggregate = sum if metric in totals else fmean
                combined = [aggregate(combo) for combo in product(*values)]
                yield dict(**key, workload="all", **distribution(aggregate(original), combined))


def evaluate(source, output, workers):
    schedule = assignments(source)
    with ProcessPoolExecutor(workers) as pool:
        tasks = [
            pool.submit(replay_cell, output, source, name, rate, schedule)
            for name, rate in product(WORKLOADS, RATES)
        ]
        rows = [r for task in tasks for r in task.result()]
    rows.extend(list(pool_rates(rows)))
    write_csv(output / "subsets.csv", rows)
    write_csv(output / "summary.csv", summarize(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in WORKLOADS:
        parser.add_argument(f"--{name}", type=Path, required=True, help="initial replay source")
    parser.add_argument("--joint", type=Path, required=True, help="joint experiment directory")
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="tuning-sensitivity-", dir=ROOT / "build"))
    print(output, flush=True)
    freeze({name: getattr(args, name) for name in WORKLOADS}, output, args.workers)
    evaluate(args.joint, output, args.workers)


if __name__ == "__main__":
    main()
