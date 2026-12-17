"""Evaluate the frozen high-depth sampling floor on controlled and mixed traffic."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import chain
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import TEST_SEEDS, sampler_config, score_run
from analysis.compare import bootstrap_interval, write_csv
from analysis.floor import FAMILIES, SEEDS, load_plans
from analysis.rate_control import CONFIRM_SEEDS
from analysis.replay import Policy, online_policy
from analysis.shapes import expectation
from experiments.confirm import WINDOWS
from experiments.transfer import MIXES, RATES


def segments(rows):
    """Split the 50 ms error sum while retaining the same covered-point denominator."""
    windows = {r["window_ms"]: r for r in rows}
    full = windows[50]
    total, middle, last = (windows[t]["absolute_error_sum"] for t in (50, 25, 10))
    n = full["covered_points"]
    high = full["high_depth_error_sum"]
    return {
        "first25": (total - middle) / n,
        "next15": (middle - last) / n,
        "last10": last / n,
        "high": high / n,
        "low": (total - high) / n,
        "high_fraction": full["high_depth_points"] / n,
    }


def run_metrics(results, events):
    indexed = defaultdict(dict)
    for row in results:
        indexed[row.policy][row.window_ms] = row
    by_event = defaultdict(list)
    for event in events:
        by_event[event["policy"], event["seq"]].append(event)
    parts = defaultdict(list)
    for (policy, _), windows in by_event.items():
        parts[policy].append(segments(windows))
    metrics = {}
    for policy, windows in indexed.items():
        full = windows[50]
        entry = {f"mae{ms}": r.mae for ms, r in windows.items()}
        entry.update(
            cost=full.cost,
            all_mae=full.all_mae,
            falling_mae=full.falling_mae,
            miss_bytes=full.noncrossing_bytes,
        )
        for field in parts[policy.label][0]:
            entry[field] = fmean(seg[field] for seg in parts[policy.label])
        metrics[policy] = entry
    return metrics


def with_ablation(plans):
    """Disable only the floor while retaining each enhanced trigger's 1% endpoint weights."""
    expanded = plans.copy()
    for before, after in (("gated", "floor"), ("ratelevel", "ratefloor")):
        selected = plans["cap-1.0", after]
        expanded["toggle", after] = selected
        expanded["toggle", before] = {Policy(before, p.args): w for p, w in selected.items()}
    return expanded


def collect_scores(source, output, rate, seeds, plans, controlled):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    folder = source / str(rate)
    deployed = yaml.safe_load((folder / "config.yaml").read_text())
    online = online_policy(deployed)
    plans = with_ablation(plans)
    if controlled and online not in plans["cap-1.0", "floor"]:
        raise ValueError(f"{rate}: deployed sampler differs from the frozen floor plan")
    policies = sorted(set(chain.from_iterable(plans.values())) | {online})
    if deployed != sampler_config(cfg, rate, online):
        raise ValueError(f"{rate}: unexpected online sampler")
    logs = defaultdict(list)
    scores = []
    endpoints = []
    for seed in seeds:
        runs = []
        for mix in ("",) if controlled else MIXES:
            details = defaultdict(list)
            results = list(
                score_run(
                    folder / mix / f"test-{seed}",
                    cfg,
                    rate,
                    seed,
                    policies,
                    WINDOWS,
                    deployed=deployed,
                    details=details,
                )
            )
            metrics = run_metrics(results, details["events"])
            runs.append((results[0].original_bytes, results[0].events, metrics))
            for p, values in metrics.items():
                endpoints.append(dict(seed=seed, mix=mix, policy=p.label, **values))
            if controlled:
                for name, rows in details.items():
                    logs[name].extend(rows)
        metrics = {}
        for p in policies:
            metrics[p] = {k: fmean(m[p][k] for _, _, m in runs) for k in runs[0][2][p]}
            metrics[p]["cost"] = sum(n * m[p]["cost"] for n, _, m in runs) / sum(
                n for n, _, _ in runs
            )
        for (plan, family), pair in plans.items():
            scores.append(
                dict(
                    service_pps=rate,
                    seed=seed,
                    plan=plan,
                    family=family,
                    events=sum(n for _, n, _ in runs),
                    **expectation(metrics, pair),
                )
            )
    directory = output / str(rate)
    directory.mkdir(parents=True, exist_ok=True)
    write_csv(directory / "endpoints.csv", endpoints)
    for key, rows in logs.items():
        write_csv(directory / f"{key}.csv", rows)
    return scores


def summarize(rows):
    """Group comparisons by seed before pooling rates or computing paired intervals."""
    rows = list(rows)
    groups = defaultdict(list)
    for row in rows:
        groups[row["plan"], row["seed"], row["family"]].append(row)
    for (plan, seed, family), group in groups.items():
        if sorted(row["service_pps"] for row in group) != list(RATES):
            raise ValueError(f"incomplete rate block for {plan}, {seed}, {family}")
        pooled = {
            "service_pps": "all",
            "seed": seed,
            "plan": plan,
            "family": family,
            "events": sum(r["events"] for r in group),
        }
        pooled.update({k: fmean(r[k] for r in group) for k in group[0] if k not in pooled})
        rows.append(pooled)
    scores = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        scores[row["service_pps"], row["plan"]][row["family"]][row["seed"]] = row
    means, differences = [], []
    for (rate, plan), families in scores.items():
        seeds = sorted(families["floor"])
        for name in FAMILIES:
            group = [families[name][s] for s in seeds]
            summary = {
                "service_pps": rate,
                "plan": plan,
                "family": name,
                "seeds": len(seeds),
                "events": sum(r["events"] for r in group),
            }
            summary.update(
                {
                    k: fmean(r[k] for r in group)
                    for k in group[0]
                    if k != "seed" and k not in summary
                }
            )
            means.append(summary)
        for a, b in (
            ("gated", "floor"),
            ("ratelevel", "ratefloor"),
            ("ratelevel", "floor"),
            ("ratefloor", "floor"),
        ):
            if plan == "toggle" and b == "floor" and a != "gated":
                continue
            for metric in (
                "mae50",
                "mae25",
                "mae10",
                "cost",
                "first25",
                "next15",
                "last10",
                "high",
                "low",
            ):
                values = [families[a][s][metric] - families[b][s][metric] for s in seeds]
                n, diff, lo, hi = bootstrap_interval(values)
                differences.append(
                    {
                        "service_pps": rate,
                        "plan": plan,
                        "first": a,
                        "second": b,
                        "metric": metric,
                        "seeds": n,
                        "difference": diff,
                        "lo95": lo,
                        "hi95": hi,
                    }
                )
    return rows, means, differences


def analyze(source, output, seeds, plans, *, controlled=False):
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = [
            pool.submit(collect_scores, source, output, rate, seeds, plans[rate], controlled)
            for rate in RATES
        ]
        rows = [row for job in jobs for row in job.result()]
    rows, means, differences = summarize(rows)
    write_csv(output / "seeds.csv", rows)
    write_csv(output / "means.csv", means)
    write_csv(output / "differences.csv", differences)
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--previous", type=Path, nargs=2, metavar=("BUDGETS", "CONTROLS"))
    args = parser.parse_args()
    root = args.root
    plans = load_plans(root, yaml.safe_load((root / "config.yaml").read_text()))
    analyze(root, root / "confirmation", SEEDS, plans, controlled=True)
    if args.previous:
        analyze(args.previous[0], root / "budgets", TEST_SEEDS, plans)
        analyze(args.previous[1], root / "controls", CONFIRM_SEEDS, plans)


if __name__ == "__main__":
    main()
