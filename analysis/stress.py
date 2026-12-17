"""Compare transferred and independently tuned samplers on each T1 workload."""

import argparse
import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import evaluate, report, tune, write_csv, write_results
from analysis.replay import Policy, candidates, online_policy
from experiments.confirm import WINDOWS
from experiments.stress import (
    KINDS,
    TEST_SEEDS,
    TRANSFER_CAPS,
    TUNE_SEEDS,
    require_pairs,
)

FAMILIES = ("asym", "levelasym", "directional", "adaptive", "level", "delta")
COST_BAND = 0.01  # Percentage points on tuning seeds


def transferred(root, grid):
    """Use the two source budgets without looking at any new scores."""
    labels = {p.label: p for p in grid}
    chosen = {}
    with (root / "transfer.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            cap = float(row["budget_pct"])
            policy = labels.get(row["policy"])
            if cap in TRANSFER_CAPS and policy is not None:
                chosen[cap, policy.name] = policy
    require_pairs(chosen)
    return chosen


def train(directory, seed, cfg, grid):
    print(f"Tuning {directory.name} seed {seed} over {len(grid)} settings", flush=True)
    return list(evaluate(directory / f"tune-{seed}", seed, grid, cfg, WINDOWS[:1], "include"))


def settings(tuning, anchor, frozen):
    """Match the tuning cost of the deployed policy and retain a common 1% cap."""
    cap = fmean(r.cost for r in tuning if r.policy == anchor and r.window_ms == WINDOWS[0])
    plans = {"transfer": frozen}
    for name, budget in (("calibrated", cap), ("one_percent", 1.0)):
        plans[name] = tune(tuning, WINDOWS[0], budgets=[budget], families=FAMILIES)
    # Isolate the choice of state trigger while holding all change limits fixed.
    groups = defaultdict(list)
    for r in tuning:
        if (
            r.window_ms == WINDOWS[0]
            and r.policy.name == "levelasym"
            and r.policy.args[2:] == anchor.args[2:]
        ):
            groups[r.policy].append(r)
    eligible = []
    for policy, runs in groups.items():
        cost = fmean(r.cost for r in runs)
        errors = [r.mae for r in runs if r.mae is not None]
        if errors and abs(cost - cap) <= COST_BAND:
            eligible.append((fmean(errors), cost, policy))
    if eligible:
        plans["cost_band"] = {(cap, "asym"): anchor, (cap, "levelasym"): min(eligible)[2]}
    return plans


def compare(directory, cfg, tuning, frozen):
    anchor = online_policy(cfg)
    plans = settings(tuning, anchor, frozen)
    symmetric = Policy("adaptive", anchor.args[:-1])
    policies = {anchor, symmetric}
    for chosen in plans.values():
        policies.update(chosen.values())
    tested = []
    details = defaultdict(list)
    for seed in TEST_SEEDS:
        tested.extend(
            evaluate(
                directory / f"test-{seed}",
                seed,
                sorted(policies),
                cfg,
                WINDOWS,
                "include",
                details=details,
            )
        )
    write_results(directory / "tuning.csv", tuning, "include")
    write_results(directory / "heldout.csv", tested, "include")
    for name in ("events", "trains"):
        write_csv(directory / f"{name}.csv", details[name])
    rows = []
    for regime, chosen in plans.items():
        for row in report(tested, chosen, WINDOWS, None, "include", FAMILIES):
            rows.append(dict(workload=directory.name, regime=regime, **row))
    for row in report(tested, {}, WINDOWS, None, "include", matched=[anchor, symmetric]):
        rows.append(dict(workload=directory.name, regime="fall_only", **row))
    return rows


def analyze(root, workers):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    grid = [p for p in candidates(cfg) if p.name in FAMILIES]
    frozen = transferred(root, grid)
    if online_policy(cfg) != frozen[1.0, "asym"]:
        raise ValueError("the deployed policy must match the source 1% selection")
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = {
            kind: [pool.submit(train, root / kind, seed, cfg, grid) for seed in TUNE_SEEDS]
            for kind in KINDS
        }
        for kind in KINDS:
            tuning = [row for job in jobs[kind] for row in job.result()]
            rows.extend(compare(root / kind, cfg, tuning, frozen))
    write_csv(root / "comparison.csv", rows)
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    analyze(args.root, args.workers)
