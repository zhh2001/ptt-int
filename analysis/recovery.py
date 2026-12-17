"""Evaluate one frozen sampler per budget across all three T1 traffic patterns."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path

import yaml

from analysis.compare import Result, evaluate, mean, report, write_csv, write_results
from analysis.replay import Policy, candidates, online_policy
from experiments.confirm import WINDOWS
from experiments.stress import KINDS

TEST_SEEDS = tuple(range(81, 89))
FAMILIES = ("gated", "levelgated", "asym", "levelasym", "adaptive", "level", "directional", "delta")
BUDGETS = (0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2)


def grid(cfg):
    """Offer the same rise limits and low-depth fall limit to both triggers."""
    gated = {"asym": "gated", "levelasym": "levelgated"}
    for policy in candidates(cfg):
        if policy.name in FAMILIES:
            yield policy
        if policy.name in gated:
            yield Policy(gated[policy.name], policy.args)


def seed_means(results):
    """Keep the three workloads sharing a seed together during resampling."""
    groups = defaultdict(list)
    for row in results:
        groups[row.seed, row.policy, row.window_ms].append(row)
    for (seed, policy, window), rows in groups.items():
        yield Result(
            seed,
            policy,
            window,
            sum(r.original_bytes for r in rows),
            sum(r.extra_bytes for r in rows),
            sum(r.events for r in rows),
            sum(r.scored for r in rows),
            mean(r.coverage for r in rows),
            mean(r.mae for r in rows),
            None,
            None,
            mean(r.all_mae for r in rows),
            mean(r.falling_mae for r in rows),
            sum(r.noncrossing_bytes for r in rows)
            if rows[0].noncrossing_bytes is not None
            else None,
        )


def test_runs(directory, cfg, policies, *, seeds=TEST_SEEDS, windows=WINDOWS):
    results = []
    details = defaultdict(list)
    for seed in seeds:
        results.extend(
            evaluate(
                directory / f"test-{seed}", seed, policies, cfg, windows, "include", details=details
            )
        )
    write_results(directory / "heldout.csv", results, "include")
    for name in ("events", "trains"):
        write_csv(directory / f"{name}.csv", details[name])
    return results


def variants(anchor):
    """Change only the fall rule of a predictive or static selection."""
    if anchor.name == "gated":
        fixed, symmetric = "asym", "adaptive"
    elif anchor.name == "levelgated":
        fixed, symmetric = "levelasym", "level"
    else:
        raise ValueError(f"unknown depth-dependent policy {anchor.name}")
    return [anchor, Policy(fixed, anchor.args), Policy(symmetric, anchor.args[:-1])]


def load_selection(root, cfg):
    """Read the frozen policy labels shared by recovery and transfer runs."""
    labels = {p.label: p for p in grid(cfg)}
    chosen = {}
    with (root / "selection.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            policy = labels[row["policy"]]
            chosen[float(row["budget_pct"]), policy.name] = policy
    if chosen[1.0, "gated"] != online_policy(cfg):
        raise ValueError("the deployed policy must match the 1% selection")
    return chosen


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    chosen = load_selection(root, cfg)
    controls = {
        family: variants(chosen[1.0, family])
        for family in ("gated", "levelgated")
        if (1.0, family) in chosen
    }
    policies = set(chosen.values())
    for group in controls.values():
        policies.update(group)
    all_runs = []
    summary = []
    matched = []
    for kind in (*KINDS, "pooled"):
        if kind == "pooled":
            runs = list(seed_means(all_runs))
            write_results(root / "heldout.csv", runs, "include")
        else:
            runs = test_runs(root / kind, cfg, sorted(policies))
            all_runs.extend(runs)
        for row in report(runs, chosen, WINDOWS, None, "include", FAMILIES):
            summary.append(dict(workload=kind, **row))
        for group in controls.values():
            for row in report(runs, {}, WINDOWS, None, "include", matched=group):
                matched.append(dict(workload=kind, **row))
    write_csv(root / "comparison.csv", summary)
    write_csv(root / "matched.csv", matched)
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
