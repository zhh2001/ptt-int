"""Test rate-specific single settings with and without workload-specific tuning."""

import argparse
import csv
from pathlib import Path
from statistics import fmean

from analysis import online
from analysis.compare import write_csv
from analysis.gap_model import group
from analysis.joint import query_points
from analysis.specialist_ties import CELL, WINDOWS, collect
from analysis.window_tuning import CAP, objectives
from experiments.immediate import FAMILIES, RATES, SEEDS
from experiments.mawi import TEST

METRICS = ("joint", "mae50", "mae10", "cost", "over")


def tuning_grid(tuning):
    for name in SEEDS:
        scores = objectives(tuning / name)
        for rate in RATES:
            for family in FAMILIES:
                points = query_points({ms: scores[rate, ms, family] for ms in WINDOWS}, 50)
                yield (name, rate, family), {p.label: p for p in points}


def select(grids, *, mean_cap):
    """Use each source once. Resolve joint loss ties by mean cost, then label."""
    if any(g.keys() != grids[0].keys() for g in grids[1:]):
        raise ValueError("source grids differ")
    feasible = []
    for label in grids[0]:
        points = [g[label] for g in grids]
        cost = fmean(p.cost for p in points)
        peak = max(p.cost for p in points)
        if (cost if mean_cap else peak) <= CAP:
            feasible.append((fmean(p.mae for p in points), cost, label, peak))
    if not feasible:
        raise ValueError("no feasible shared setting")
    loss, cost, policy, peak = min(feasible)
    return {
        "policy": policy,
        "tune_mae": loss,
        "tune_cost": cost,
        "max_tune_cost": peak,
        "feasible": len(feasible),
    }


def source_choices(grid):
    """Choose shared and leave-one-workload-out settings before reading any target plans."""
    for rate in RATES:
        for family in FAMILIES:
            for held_out in (None, *SEEDS):
                sources = [w for w in SEEDS if w != held_out]
                grids = [grid[w, rate, family] for w in sources]
                targets = [held_out] if held_out else [*SEEDS, "mawi"]
                for mean_cap in (False, True):
                    result = select(grids, mean_cap=mean_cap)
                    mode = "heldout" if held_out else "shared"
                    for target in targets:
                        yield {
                            "workload": target,
                            "service_pps": rate,
                            "family": family,
                            "mode": mode + ("_mean" if mean_cap else ""),
                            "sources": "+".join(sources),
                            **result,
                        }


def choices(tuning, runs, mawi_plans):
    shared = list(source_choices(dict(tuning_grid(tuning))))
    local = {}
    for name in (*SEEDS, "mawi"):
        folder = mawi_plans if name == "mawi" else runs / name
        with (folder / "plans.csv").open(newline="") as stream:
            for r in csv.DictReader(stream):
                if r["plan"] != "single-50" or r["family"] not in FAMILIES:
                    continue
                rate = int(r["service_pps"])
                local[name, rate, r["family"]] = r["policy"]
                yield {
                    "workload": name,
                    "service_pps": rate,
                    "family": r["family"],
                    "mode": "local",
                    "sources": name,
                    "policy": r["policy"],
                    "tune_mae": float(r["tune_mae"]),
                    "tune_cost": float(r["tune_cost"]),
                    "max_tune_cost": float(r["tune_cost"]),
                    "feasible": "",
                    "joint": r["policy"],
                }
    for row in shared:
        yield dict(row, joint=local[row["workload"], row["service_pps"], row["family"]])


def trace_means(data, mawi):
    """Count over-cap traces before averaging the two deployments of a seed."""
    if mawi:
        if len(data) != 1:
            raise ValueError("expected one capture per MAWI date and rate")
    elif sorted(r["deployed"] for r in data) != sorted(FAMILIES):
        raise ValueError("expected both deployment traces per seed and rate")
    result = {k: fmean(r[k] for r in data) for k in ("mae50", "mae10", "cost")}
    result["joint"] = (result["mae50"] + result["mae10"]) / 2
    result["over"] = fmean(r["cost"] > CAP for r in data)
    result["max_cost"] = max(r["cost"] for r in data)
    return result


def pairs(selected, traces):
    by_cell = group(selected, *CELL)
    for (name, rate, seed), data in group(traces, *online.PAIR).items():
        scores = {
            label: trace_means(rows, name == "mawi")
            for (label,), rows in group(data, "policy").items()
        }
        settings = {(r["mode"], r["family"]): scores[r["policy"]] for r in by_cell[name, rate]}
        for (mode,) in group(by_cell[name, rate], "mode"):
            row = {"workload": name, "service_pps": rate, "seed": seed, "mode": mode}
            for family in FAMILIES:
                point, base = settings[mode, family], settings["local", family]
                row[f"{family}_max_cost"] = point["max_cost"]
                for metric in METRICS:
                    row[f"{family}_{metric}"] = point[metric]
                    row[f"{family}_change_{metric}"] = point[metric] - base[metric]
            pred, depth = FAMILIES
            for metric in METRICS:
                for field in (metric, f"change_{metric}"):
                    row[field] = row[f"{depth}_{field}"] - row[f"{pred}_{field}"]
            yield row


def summary_cells(rows):
    """Summarize one population, adding cross-family means only for synthetic traffic."""
    for (mode,), subset in group(rows, "mode").items():
        public = subset[0]["workload"] == "mawi"
        for name, rate, data in online.summary_cells(subset):
            if name != "all" or not public:
                yield mode, name, rate, data
        if not public:
            for (rate,), data in group(subset, "service_pps").items():
                yield mode, "all", rate, data


def summary(rows, *, mawi=False):
    draws = online.seed_draws({"mawi": TEST} if mawi else SEEDS)
    for mode, name, rate, data in summary_cells(rows):
        groups = group(data, "workload", "seed")
        for metric in METRICS:
            result = {
                "mode": mode,
                "workload": name,
                "service_pps": rate,
                "pairs": len(data),
                "metric": metric,
                **online.seed_interval(data, groups, name, metric, draws),
            }
            for family in FAMILIES:
                result[family] = fmean(r[f"{family}_{metric}"] for r in data)
            for prefix in ("", "prompt_", "instant_"):
                field = f"{prefix}change_{metric}"
                interval = online.seed_interval(data, groups, name, field, draws)
                for key, value in interval.items():
                    result[f"{prefix}change_{key}"] = value
            yield result


def overhead(rows):
    for mode, name, rate, data in summary_cells(rows):
        count = 1 if name == "mawi" else 2
        cells = group(data, *CELL)
        for family in FAMILIES:
            yield {
                "mode": mode,
                "workload": name,
                "service_pps": rate,
                "family": family,
                "traces": count * len(data),
                "over": int(count * sum(r[f"{family}_over"] for r in data)),
                "cells": len(cells),
                "cells_over": sum(
                    fmean(r[f"{family}_cost"] for r in c) > CAP for c in cells.values()
                ),
                "cost": fmean(r[f"{family}_cost"] for r in data),
                "max_cost": max(r[f"{family}_max_cost"] for r in data),
            }


def run(tuning, deployment, mawi, mawi_plans, output, workers):
    output.mkdir(parents=True)
    runs = deployment / "runs"
    selected = list(choices(tuning, runs, mawi_plans))
    write_csv(output / "choices.csv", selected)
    traces, scores, results, costs = [], [], [], []
    for public, root in ((False, runs), (True, mawi)):
        plans = [r for r in selected if (r["workload"] == "mawi") == public]
        captures = collect(root, plans, workers, mawi=public)
        rows = list(pairs(plans, captures))
        traces.extend(captures)
        scores.extend(rows)
        results.extend(summary(rows, mawi=public))
        costs.extend(overhead(rows))
    write_csv(output / "traces.csv", traces)
    write_csv(output / "pairs.csv", scores)
    write_csv(output / "summary.csv", results)
    write_csv(output / "overhead.csv", costs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuning", type=Path, help="state update comparison directory")
    parser.add_argument("deployment", type=Path, help="paired deployment directory with runs/")
    parser.add_argument("mawi", type=Path, help="MAWI capture directory")
    parser.add_argument(
        "mawi_plans", type=Path, help="MAWI comparison directory with plans.csv"
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    run(**vars(args))


if __name__ == "__main__":
    main()
