"""Measure the effect of extending near and far projections on paired T1 traces."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import evaluate, report, write_csv
from analysis.epochs import window_parts
from analysis.model import port_config
from analysis.recovery import load_selection, seed_means
from analysis.replay import Policy
from experiments.confirm import WINDOWS
from experiments.horizons import HORIZONS, PRIMARY, RATE, SEEDS, settings
from experiments.transfer import MIXES, TEST_SEEDS


def variants(cfg, selected):
    """The two static controls share the epoch of their respective predictive controls."""
    predictive, static = selected[1.0, "gated"], selected[1.0, "levelgated"]
    cases = {mode: (settings(cfg, mode), predictive) for mode in HORIZONS}
    cases["fixed"] = cfg, predictive
    cases["static"] = settings(cfg, "original"), static
    cases["static-fixed"] = cfg, static
    return cases


def describe(cases):
    for mode, (cfg, policy) in cases.items():
        p = port_config(cfg, 2, 2)["predictor"]
        predictive = policy.name == "gated"
        yield {
            "mode": mode,
            "base_policy": policy.label,
            "epoch_us": p["epoch_us"],
            "near_us": p["epoch_us"] * p["near_horizon"] if predictive else None,
            "far_us": p["epoch_us"] * p["far_horizon"] if predictive else None,
        }


def compare_dataset(directory, dataset, seeds, cases, deployed):
    tables = defaultdict(list)
    pooled = []
    # Name each series separately even when two variants use the same base policy.
    order = [Policy(PRIMARY)] + [Policy(mode) for mode in cases if mode != PRIMARY]

    def summarize(mix, results):
        for row in report(results, {}, WINDOWS, None, "include", matched=order):
            row["mode"] = row.pop("policy")
            row["diff_vs_primary"] = row.pop("diff_vs_ptt")
            row["budget_pct"] = 1.0
            tables["comparison"].append(dict(dataset=dataset, mix=mix, **row))
        for r in results:
            data = r._asdict()
            data["mode"] = data.pop("policy").label
            tables["heldout"].append(dict(dataset=dataset, mix=mix, overhead_pct=r.cost, **data))

    for mix in MIXES:
        tested = []
        for mode, (cfg, policy) in cases.items():
            details = defaultdict(list)
            for seed in seeds:
                run = directory / str(RATE) / mix / f"test-{seed}"
                rows = evaluate(
                    run,
                    seed,
                    [policy],
                    cfg,
                    WINDOWS,
                    "include",
                    details=details,
                    deployed_cfg=deployed,
                )
                tested.extend(row._replace(policy=Policy(mode)) for row in rows)
            for name, rows in details.items():
                tables[name].extend(
                    dict(dataset=dataset, mix=mix, mode=mode, **row) for row in rows
                )
        summarize(mix, tested)
        pooled.extend(tested)
    summarize("pooled", list(seed_means(pooled)))
    return tables


def segment_means(parts):
    """Average events per run, then equally weight mixes within a seed."""
    groups = defaultdict(list)
    for row in parts:
        groups[row["dataset"], row["seed"], row["mode"], row["mix"]].append(row)
    pooled = defaultdict(list)
    for (dataset, seed, mode, mix), rows in groups.items():
        metrics = {
            k: fmean(r[k] for r in rows) for k in rows[0] if k.startswith(("early_", "late_"))
        }
        pooled[dataset, seed, mode].append(metrics)
        yield dict(dataset=dataset, seed=seed, mode=mode, mix=mix, **metrics)
    for (dataset, seed, mode), rows in pooled.items():
        yield dict(
            dataset=dataset,
            seed=seed,
            mode=mode,
            mix="pooled",
            **{k: fmean(r[k] for r in rows) for k in rows[0]},
        )


def lead_shifts(events):
    """Measure how much earlier the active spell and its first record occur per crossing."""
    keys = ("dataset", "mix", "seed", "seq")
    pairs = defaultdict(dict)
    for row in events:
        if row["window_ms"] == WINDOWS[0] and row["mode"] in ("original", PRIMARY):
            pairs[tuple(row[k] for k in keys)][row["mode"]] = row
    for key, pair in pairs.items():
        base, extended = pair["original"], pair[PRIMARY]
        delta = {}
        for field in (
            "elevated_lead_us",
            "elevated_sample_lead_us",
            "burst_lead_us",
            "burst_sample_lead_us",
        ):
            a, b = base[field], extended[field]
            delta[field] = None if a is None or b is None else b - a
        yield dict(zip(keys, key, strict=True), **delta)


def analyze(source, root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    cases = variants(cfg, load_selection(root, cfg))
    deployed = yaml.safe_load((root / str(RATE) / "config.yaml").read_text())
    if deployed != cases[PRIMARY][0]:
        raise ValueError("the confirmation deployment must extend only the far horizon")
    write_csv(root / "variants.csv", describe(cases))
    tables = defaultdict(list)
    with ProcessPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(compare_dataset, source, "transfer", TEST_SEEDS, cases, cfg),
            pool.submit(compare_dataset, root, "confirmation", SEEDS, cases, deployed),
        ]
        for job in jobs:
            for name, rows in job.result().items():
                tables[name].extend(rows)
    tables["lead-shifts"] = list(lead_shifts(tables["events"]))
    tables["segments"] = list(window_parts(tables["events"]))
    write_csv(root / "segment-means.csv", segment_means(tables["segments"]))
    for name, rows in tables.items():
        write_csv(root / f"{name}.csv", rows)
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="fixed-epoch transfer run")
    parser.add_argument("root", type=Path, help="horizon confirmation run")
    args = parser.parse_args()
    analyze(args.source, args.root)
