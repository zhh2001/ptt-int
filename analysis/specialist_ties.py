"""Measure sensitivity to tied window specialists on paired deployment traces."""

import argparse
import csv
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis import online
from analysis.applicability import labeled_trace
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.gap_model import group
from analysis.immediate import variants
from analysis.immediate_online import sharing_pairs, summarize_sharing
from analysis.mawi import capture_path
from analysis.replay import replay
from analysis.window_tuning import objectives, specialist_ties
from control.generate_p4_params import ROOT
from experiments.immediate import FAMILIES, RATES, SEEDS
from experiments.mawi import TEST

WINDOWS = (50, 10)
RULES = ("cost", "other")
CELL = ("workload", "service_pps")
TRACE = (*online.PAIR, "deployed")


def candidates(tuning, runs, *, mawi=False):
    """Use calibration losses alone and preserve the originally deployed joint label."""
    sources = (
        [("mawi", tuning, tuning)]
        if mawi
        else [(name, tuning / name, runs / name) for name in SEEDS]
    )
    for name, scores_dir, plans_dir in sources:
        scores = objectives(scores_dir)
        with (plans_dir / "plans.csv").open(newline="") as stream:
            frozen = {
                (int(r["service_pps"]), r["family"], r["plan"]): r["policy"]
                for r in csv.DictReader(stream)
            }
        for rate in RATES:
            for family in FAMILIES:
                joint = frozen[rate, family, "single-50"]
                for ms, plan in ((50, "single-0"), (10, "single-100")):
                    tied = specialist_ties(scores, rate, family, ms)
                    other_ms = 10 if ms == 50 else 50
                    other = {p.label: p.mae for p in scores[rate, other_ms, family]}
                    original = min(tied, key=lambda p: (p.cost, p.label))
                    if original.label != frozen[rate, family, plan]:
                        raise ValueError(
                            f"original selection differs for {name}/{rate}/{family}/{ms}"
                        )
                    for p in tied:
                        yield {
                            "workload": name,
                            "service_pps": rate,
                            "family": family,
                            "window_ms": ms,
                            "policy": p.label,
                            "joint": joint,
                            "selected_cost": p == original,
                            "selected_other": p == tied[0],
                            "tune_other": other[p.label],
                            "tune_mae": p.mae,
                            "tune_cost": p.cost,
                        }


def replay_trace(folder, cfg, policies, joint, workload, rate, seed, deployed):
    """Run each candidate once across the full trace, including noncrossing episodes."""
    trace, kinds = labeled_trace(folder)
    rows = []
    for policy in policies:
        result = replay(
            trace,
            policy,
            sampler_config(cfg, rate, policy),
            verify=policy.label == joint.get(deployed),
        )
        errors = online.score_windows(result.points, kinds, cfg["queue"], folder, WINDOWS)
        rows.append(
            {
                "workload": workload,
                "service_pps": rate,
                "seed": seed,
                "deployed": deployed,
                "sampler": policy.name,
                "policy": policy.label,
                "cost": 100 * sum(result.extra_bytes) / trace.original_bytes,
                **{f"mae{ms}": online.event_means(errors[ms]) for ms in WINDOWS},
            }
        )
    return rows


def captures(runs, name, rate):
    if name == "mawi":
        for date in TEST:
            folder = capture_path(runs / name, rate, date)
            yield folder, date, folder.parent.name
    else:
        for seed in SEEDS[name]:
            for deployed in FAMILIES:
                yield runs / name / str(rate) / deployed / f"test-{seed}", seed, deployed


def collect(runs, choices, workers, *, mawi=False):
    config = runs / "config.yaml" if mawi else ROOT / "config/change.yaml"
    cfg = yaml.safe_load(config.read_text())
    grid = {p.label: p for p in variants(cfg) if p.name in FAMILIES}
    jobs = []
    with ProcessPoolExecutor(workers) as pool:
        for (name, rate), data in group(choices, *CELL).items():
            joint = {r["family"]: r["joint"] for r in data}
            labels = {r["policy"] for r in data} | set(joint.values())
            policies = [grid[label] for label in sorted(labels)]
            for folder, seed, deployed in captures(runs, name, rate):
                jobs.append(
                    pool.submit(
                        replay_trace, folder, cfg, policies, joint, name, rate, seed, deployed
                    )
                )
        return [r for job in jobs for r in job.result()]


def references(choices, traces, rule):
    """Both rules keep one selection per policy, condition and window across all runs."""
    selected = {
        (r["workload"], r["service_pps"], r["family"], r["window_ms"]): r
        for r in choices
        if r[f"selected_{rule}"]
    }
    for (name, rate, _, _), data in group(traces, *TRACE).items():
        by_policy = {r["policy"]: r for r in data}
        for family in FAMILIES:
            cell = (name, rate, family)
            row = by_policy[selected[*cell, 50]["joint"]].copy()
            for ms in WINDOWS:
                specialist = by_policy[selected[*cell, ms]["policy"]]
                row[f"specialist{ms}"] = specialist[f"mae{ms}"]
                row[f"specialist_cost{ms}"] = specialist["cost"]
            row["joint"] = (row["mae50"] + row["mae10"]) / 2
            row["separate"] = (row["specialist50"] + row["specialist10"]) / 2
            row["extra"] = row["joint"] - row["separate"]
            yield row


def candidate_means(choices, traces):
    """Average each fixed label over all traces in its condition before taking extrema."""
    cells = group(traces, *CELL, "policy")
    for row in choices:
        ms = row["window_ms"]
        data = cells[row["workload"], row["service_pps"], row["policy"]]
        yield dict(
            row,
            mae=fmean(r[f"mae{ms}"] for r in data),
            test_cost=fmean(r["cost"] for r in data),
        )


def bounds(settings, joint):
    """Exact extrema of the gaps over independent choices for each family and window."""
    groups = group(settings, "family", "window_ms")
    pred, depth = FAMILIES
    windows = {}
    for ms in WINDOWS:
        p = [r["mae"] for r in groups[pred, ms]]
        d = [r["mae"] for r in groups[depth, ms]]
        windows[ms] = (min(d) - max(p), max(d) - min(p))
        yield f"specialist{ms}", windows[ms]
    lo, hi = (fmean(v) for v in zip(*windows.values(), strict=True))
    yield "separate", (lo, hi)
    yield "extra", (joint - hi, joint - lo)


def ranges(settings, pairs):
    by_cell = group(pairs, *CELL)
    cells = []
    for key, data in group(settings, *CELL).items():
        gap = fmean(p["joint"] for p in by_cell[key])
        cells.append(dict(zip(CELL, key), **dict(bounds(data, gap))))
    for name, rate, data in online.summary_cells(cells):
        for metric in ("specialist50", "specialist10", "separate", "extra"):
            yield {
                "workload": name,
                "service_pps": rate,
                "metric": metric,
                "low": fmean(r[metric][0] for r in data),
                "high": fmean(r[metric][1] for r in data),
            }


def analyze(choices, traces, output, *, mawi=False):
    means = list(candidate_means(choices, traces))
    write_csv(output / "settings.csv", means)
    seeds = {"mawi": TEST} if mawi else SEEDS
    pairs = {
        rule: list(sharing_pairs(references(choices, traces, rule), shared_trace=mawi))
        for rule in RULES
    }
    write_csv(
        output / "ranges.csv",
        (r for r in ranges(means, pairs["cost"]) if not mawi or r["workload"] != "all"),
    )
    write_csv(
        output / "pairs.csv",
        (dict(rule=rule, **p) for rule, rows in pairs.items() for p in rows),
    )
    write_csv(
        output / "summary.csv",
        (
            dict(rule=rule, **r)
            for rule, rows in pairs.items()
            for r in summarize_sharing(rows, seeds)
            if not mawi or r["workload"] != "all"
        ),
    )


def run(tuning, runs, output, workers, *, mawi=False):
    output.mkdir(parents=True)
    choices = list(candidates(tuning, runs, mawi=mawi))
    write_csv(output / "candidates.csv", choices)
    traces = collect(runs, choices, workers, mawi=mawi)
    write_csv(output / "traces.csv", traces)
    analyze(choices, traces, output, mawi=mawi)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuning", type=Path, help="state update comparison directory")
    parser.add_argument("deployment", type=Path, help="paired deployment directory with runs/")
    parser.add_argument("output", type=Path)
    parser.add_argument("--mawi", nargs=2, type=Path, metavar=("CAPTURES", "SELECTIONS"))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    run(args.tuning, args.deployment / "runs", args.output, args.workers)
    if args.mawi:
        captures, selections = args.mawi
        run(selections, captures, args.output / "mawi", args.workers, mawi=True)


if __name__ == "__main__":
    main()
