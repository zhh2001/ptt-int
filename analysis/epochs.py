"""Pair rate-normalized and fixed predictor epochs on the same T1 dequeues."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import evaluate, paired_interval, report, write_csv
from analysis.recovery import load_selection, seed_means
from analysis.transfer import windows_for
from experiments.epochs import CONFIRM_SEEDS, normalized_config
from experiments.transfer import MIXES, RATES, TEST_SEEDS

FAMILIES = ("gated", "levelgated")


def epoch_effects(runs):
    """Pair the same trigger and thresholds across epoch settings."""
    groups = defaultdict(list)
    for mode, rows in runs.items():
        for r in rows:
            groups[mode, r.policy, r.window_ms].append(r)
    for mode, policy, window in groups:
        if mode != "fixed":
            continue
        fixed = groups[mode, policy, window]
        normalized = groups["normalized", policy, window]
        n, diff, lower, upper = paired_interval(fixed, normalized)
        costs = {r.seed: r.cost for r in normalized}
        yield {
            "policy": policy.label,
            "window_ms": window,
            "pairs": n,
            "mae_fixed_minus_normalized": diff,
            "lo95": lower,
            "hi95": upper,
            "cost_pp_fixed_minus_normalized": fmean(r.cost - costs[r.seed] for r in fixed),
        }


def window_parts(events):
    """Split each 50 ms error into additive contributions using the event's full denominator."""
    keys = ("dataset", "mix", "mode", "seed", "policy", "kind", "seq")
    late = {tuple(r[k] for k in keys): r for r in events if r["window_ms"] == 25}
    for full in events:
        if full["window_ms"] != 50 or not full["covered_points"]:
            continue
        key = tuple(full[k] for k in keys)
        recent = late[key]
        total = full["covered_points"]
        yield {
            **dict(zip(keys, key, strict=True)),
            "early_points": total - recent["covered_points"],
            "late_points": recent["covered_points"],
            **{
                f"{part}_{field}": value
                for field in ("samples", "watch_samples", "burst_samples")
                for part, value in (("early", full[field] - recent[field]), ("late", recent[field]))
            },
            "early_contribution": (full["absolute_error_sum"] - recent["absolute_error_sum"])
            / total,
            "late_contribution": recent["absolute_error_sum"] / total,
        }


def summaries(runs, selected, windows, context):
    for mode, results in runs.items():
        for row in report(results, selected, windows, None, "include", FAMILIES):
            yield dict(context, mode=mode, **row)


def compare_rate(source, root, rate, cfg, selected):
    normalized = yaml.safe_load((root / str(rate) / "config.yaml").read_text())
    if normalized != normalized_config(cfg, rate):
        raise ValueError(f"unexpected bottleneck epoch configuration at {rate} packets/s")
    windows = windows_for(rate)
    policies = sorted(set(selected.values()))
    primary = {selected[1.0, family].label for family in FAMILIES}
    tables = defaultdict(list)

    def record(dataset, mix, runs):
        context = {"dataset": dataset, "service_pps": rate, "mix": mix}
        tables["comparison"].extend(summaries(runs, selected, windows, context))
        tables["effects"].extend(dict(context, **r) for r in epoch_effects(runs))
        for mode, rows in runs.items():
            for r in rows:
                data = dict(r._asdict(), policy=r.policy.label, overhead_pct=r.cost)
                tables["heldout"].append(dict(context, mode=mode, **data))

    for dataset, directory, mixes, seeds, deployed in (
        ("transfer", source, MIXES, TEST_SEEDS, cfg),
        ("confirmation", root, ("balanced",), CONFIRM_SEEDS, normalized),
    ):
        pooled = defaultdict(list)
        for mix in mixes:
            runs = defaultdict(list)
            for mode, settings in (("fixed", cfg), ("normalized", normalized)):
                details = defaultdict(list)
                for seed in seeds:
                    run = directory / str(rate) / mix / f"test-{seed}"
                    runs[mode].extend(
                        evaluate(
                            run,
                            seed,
                            policies,
                            settings,
                            windows,
                            "include",
                            details=details,
                            deployed_cfg=deployed,
                        )
                    )
                pooled[mode].extend(runs[mode])
                for name, rows in details.items():
                    tables[name].extend(
                        dict(dataset=dataset, mix=mix, mode=mode, **row)
                        for row in rows
                        if row["policy"] in primary
                    )
            record(dataset, mix, runs)
        if len(mixes) > 1:
            record(
                dataset, "pooled", {mode: list(seed_means(rows)) for mode, rows in pooled.items()}
            )
    write_csv(root / str(rate) / "segments.csv", window_parts(tables["events"]))
    for name in ("events", "trains"):
        write_csv(root / str(rate) / f"{name}.csv", tables.pop(name))
    return tables


def analyze(source, root):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    selected = {k: p for k, p in load_selection(source, cfg).items() if p.name in FAMILIES}
    tables = defaultdict(list)
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = [pool.submit(compare_rate, source, root, rate, cfg, selected) for rate in RATES]
        for job in jobs:
            for name, rows in job.result().items():
                tables[name].extend(rows)
    for name, rows in tables.items():
        write_csv(root / f"{name}.csv", rows)
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="fixed-epoch transfer run")
    parser.add_argument("root", type=Path, help="normalized confirmation run")
    args = parser.parse_args()
    analyze(args.source, args.root)
