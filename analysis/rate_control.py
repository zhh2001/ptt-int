"""Compare the frozen predictor with independently rate-scaled WATCH and BURST depths."""

import argparse
import csv
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import (
    TEST_SEEDS,
    TUNE_SEEDS,
    candidates,
    choose,
    evaluate_plans,
    score_run,
    selections,
)
from analysis.compare import paired_interval, report, write_csv
from analysis.recovery import BUDGETS, seed_means
from analysis.replay import Policy, level_policy
from experiments.confirm import WINDOWS
from experiments.epochs import normalized_config
from experiments.transfer import MIXES, RATES

CONFIRM_SEEDS = tuple(range(141, 149))
RULES = ("depth", "delay", "margin")
FAMILIES = ("gated", "levelgated", "ratelevel")


def grid(cfg):
    """Exclude inversions at any rate, allowing equal thresholds."""
    configs = [normalized_config(cfg, rate) for rate in RATES]
    for base in candidates(cfg):
        if base.name != "levelgated":
            continue
        for rules in product(RULES, repeat=2):
            p = Policy("ratelevel", (*base.args, *rules))
            levels = [level_policy(p, local, (2, 2)).args[:2] for local in configs]
            if all(w <= b for w, b in levels):
                yield p


def score_trace(source, rate, mix, seed, policies):
    """Reuse exact T1 scores when both ports make the same decisions."""
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    local = normalized_config(cfg, rate)
    folder = source / str(rate) / mix
    run = folder / f"tune-{seed}"
    with (run / "queue_trace.csv").open(newline="") as stream:
        peak = max(int(r["qdepth"]) for r in csv.DictReader(stream) if r["switch_id"] == "1")

    def key(base, effective):
        w, b = base.args[:2]
        # All upstream thresholds above the trace maximum are unreachable.
        return min(w, peak + 1), min(b, peak + 1), effective

    cache = {}
    with (folder / f"tuning-{seed}.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["policy"].startswith("levelgated-"):
                base = Policy("levelgated", tuple(map(int, row["policy"].split("-")[1:])))
                cache[key(base, base)] = (
                    float(row["mae"]),
                    int(row["extra_bytes"]),
                    int(row["original_bytes"]),
                )
    keys = [key(p, level_policy(p, local, (2, 2))) for p in policies]
    missing = {k: p for k, p in zip(keys, policies, strict=True) if k not in cache}
    rows = score_run(run, cfg, rate, seed, missing.values(), (50,), deployed=cfg)
    for k, row in zip(missing, rows, strict=True):
        cache[k] = row.mae, row.extra_bytes, row.original_bytes
    print(f"{rate} {mix} seed {seed}: {len(missing)} additional replays", flush=True)
    return [cache[k] for k in keys]


def tune(source, root, workers):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    policies = list(grid(cfg))
    print(f"{len(policies)} rate-aware candidates", flush=True)
    scores = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (rate, seed, mix): pool.submit(score_trace, source, rate, mix, seed, policies)
            for rate in RATES
            for seed in TUNE_SEEDS
            for mix in MIXES
        }
        for rate in RATES:
            for i, p in enumerate(policies):
                per_seed = []
                for seed in TUNE_SEEDS:
                    rows = [jobs[rate, seed, mix].result()[i] for mix in MIXES]
                    mae = fmean(r[0] for r in rows)
                    cost = 100 * sum(r[1] for r in rows) / sum(r[2] for r in rows)
                    per_seed.append((mae, cost))
                scores[rate, p.label] = fmean(m for m, _ in per_seed), fmean(c for _, c in per_seed)
    write_csv(
        root / "tuning.csv",
        (
            {"service_pps": rate, "policy": label, "mae_packets": m, "overhead_pct": c}
            for (rate, label), (m, c) in scores.items()
        ),
    )
    freeze_controls(root)


def constrained(scores, policies, limits):
    """Use the predictor's achieved tuning costs as separate ceilings at each rate."""
    selected = {}
    for cap, ceilings in limits.items():
        feasible = [
            p for p in policies if all(scores[rate, p.label][1] <= ceilings[rate] for rate in RATES)
        ]
        selected.update(choose(scores, feasible, RATES, budgets=(cap,)))
    return selected


def freeze_controls(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    policies = list(grid(cfg))
    with (root / "tuning.csv").open(newline="") as stream:
        scores = {
            (int(r["service_pps"]), r["policy"]): (
                float(r["mae_packets"]),
                float(r["overhead_pct"]),
            )
            for r in csv.DictReader(stream)
        }
    limits = {}
    with (root / "baseline.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            if r["strategy"] == "shared" and r["family"] == "gated" and r["policy"]:
                limits.setdefault(float(r["budget_pct"]), {})[int(r["service_pps"])] = float(
                    r["tune_overhead_pct"]
                )
    plans = {
        "shared": choose(scores, policies, RATES),
        "predictive_cost": constrained(scores, policies, limits),
    }
    rows = []
    for strategy, winners in plans.items():
        for rate in RATES:
            local = normalized_config(cfg, rate)
            for cap in BUDGETS:
                p = winners.get((cap, "ratelevel"))
                w, b = level_policy(p, local, (2, 2)).args[:2] if p else (None, None)
                mae, cost = scores[rate, p.label] if p else (None, None)
                rows.append(
                    {
                        "strategy": strategy,
                        "service_pps": rate,
                        "budget_pct": cap,
                        "ceiling_pct": cap
                        if strategy == "shared"
                        else limits.get(cap, {}).get(rate),
                        "policy": p.label if p else None,
                        "watch_packets": w,
                        "burst_packets": b,
                        "tune_mae": mae,
                        "tune_overhead_pct": cost,
                    }
                )
    write_csv(root / "selection.csv", rows)


def selected_plans(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    baseline = selections(root, cfg, RATES[0], "baseline.csv")["shared"]
    plans = {
        "shared": baseline,
        "predictive_cost": {k: p for k, p in baseline.items() if p.name == "gated"},
    }
    labels = {p.label: p for p in grid(cfg)}
    with (root / "selection.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if int(row["service_pps"]) == RATES[0] and row["policy"]:
                plans[row["strategy"]][float(row["budget_pct"]), "ratelevel"] = labels[
                    row["policy"]
                ]
    return plans


def control_gain(results, chosen, rate):
    """Compare the two depth controls even at caps with no feasible predictor."""
    for cap in BUDGETS:
        fixed = chosen.get((cap, "levelgated"))
        scaled = chosen.get((cap, "ratelevel"))
        if fixed is None or scaled is None:
            continue
        base = [r for r in results if r.window_ms == WINDOWS[0] and r.policy == fixed]
        aware = [r for r in results if r.window_ms == WINDOWS[0] and r.policy == scaled]
        n, diff, lower, upper = paired_interval(base, aware)
        yield {
            "service_pps": rate,
            "budget_pct": cap,
            "pairs": n,
            "mae_fixed_minus_aware": diff,
            "lo95": lower,
            "hi95": upper,
            "overhead_pp_fixed_minus_aware": fmean(r.cost for r in base)
            - fmean(r.cost for r in aware),
        }


def analyze_set(source, output, seeds, plans):
    rows = []
    gains = []
    heldout = []
    runs = []
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = {
            rate: pool.submit(
                evaluate_plans,
                source,
                rate,
                plans,
                seeds,
                FAMILIES,
                output / str(rate),
                detail_plans=tuple(plans),
            )
            for rate in RATES
        }
        for rate, job in jobs.items():
            summary, pooled = job.result()
            rows.extend(summary)
            gains.extend(control_gain(pooled, plans["shared"], rate))
            for r in pooled:
                data = dict(r._asdict(), policy=r.policy.label, overhead_pct=r.cost)
                heldout.append(dict(service_pps=rate, **data))
                if r.window_ms in WINDOWS:
                    runs.append(r)
    combined = list(seed_means(runs))
    for strategy, chosen in plans.items():
        for row in report(combined, chosen, WINDOWS, None, "include", FAMILIES):
            rows.append(dict(service_pps="all", mix="pooled", strategy=strategy, **row))
    gains.extend(control_gain(combined, plans["shared"], "all"))
    write_csv(output / "control-gain.csv", gains)
    write_csv(output / "comparison.csv", rows)
    write_csv(output / "heldout.csv", heldout)
    print(output / "comparison.csv", flush=True)


def analyze(source, root):
    plans = selected_plans(root)
    analyze_set(source, root / "replay", TEST_SEEDS, plans)
    analyze_set(root, root / "confirmation", CONFIRM_SEEDS, plans)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="budget experiment")
    parser.add_argument("root", type=Path, help="rate-aware control experiment")
    args = parser.parse_args()
    analyze(args.source, args.root)
