"""Pair MAWI replay errors within each capture date and service rate."""

import argparse
import csv
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

from analysis.applicability import labeled_trace
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES
from analysis.gap_model import group
from analysis.online import seed_draws
from analysis.queue_queries import METRICS, WINDOWS, band_totals, contrasts, run_scores
from analysis.reconstruction import mark_crossings
from analysis.replay import online_policy, replay
from analysis.shapes import expectation
from analysis.window_tuning import candidates
from experiments.mawi import SIZE, TEST
from experiments.transfer import RATES

MODES = ("matched", "cap", "single")
FIELDS = ("cost_pct", "mae", "lower", "upper", "remaining", *METRICS)


def score_record(scores, ms, queue):
    """Keep the release threshold as an individual query alongside the band totals."""
    release = queue["release_threshold_packets"]
    crossing = queue["event_threshold_packets"]
    errors = ((level, row["wrong"]) for (window, level), row in scores.items() if window == ms)
    return dict(**band_totals(errors, release, crossing), **scores[ms, release])


def capture_path(folder, rate, date):
    """Find the one completed capture for a date and service rate."""
    paths = [folder / str(rate) / f / f"test-{date}" for f in FAMILIES]
    (path,) = [p for p in paths if (p / "complete").exists()]
    return path


def replay_date(folder, cfg, plans, rate, date):
    """Replay each frozen setting once on the complete two-port history."""
    path = capture_path(folder, rate, date)
    active = online_policy(yaml.safe_load((path.parent / "config.yaml").read_text()))
    if plans["single-50", path.parent.name] != {active: 1.0}:
        raise ValueError(f"unexpected active sampler in {path}")
    trace, kinds = labeled_trace(path)
    with (path / "trains.csv").open(newline="") as stream:
        dilation = [float(r["dilation"]) for r in csv.DictReader(stream)]
    runs = {
        policy: replay(trace, policy, sampler_config(cfg, rate, policy), verify=policy == active)
        for policy in dict.fromkeys(p for weights in plans.values() for p in weights)
    }
    return trace, kinds, active, dilation, runs


def score_date(folder, cfg, plans, rate, date):
    trace, kinds, active, dilation, runs = replay_date(folder, cfg, plans, rate, date)
    stretched_events = sum(
        dilation[(point.port_seq - 1) // SIZE] > 1
        for point, crossing in mark_crossings(trace.bottleneck, cfg["queue"])
        if crossing
    )
    values = {ms: {} for ms in (*WINDOWS, "joint")}
    for policy, run in runs.items():
        scores, events = run_scores(run.points, kinds, ("mawi",), cfg["queue"])
        cost = 100 * sum(run.extra_bytes) / trace.original_bytes
        for ms, metrics in values.items():
            metrics[policy] = dict(cost_pct=cost, **score_record(scores, ms, cfg["queue"]))
    rows = []
    for ms, metrics in values.items():
        for mode in MODES:
            for family in FAMILIES:
                result = expectation(metrics, plans[f"{mode}-50", family])
                # Ground truth is shared, independent of the mixture weights.
                result["actual"] = metrics[active]["actual"]
                rows.append(
                    dict(
                        study=mode,
                        workload="mawi",
                        seed=date,
                        service_pps=rate,
                        active=active.name,
                        family=family,
                        events=events,
                        stretched_events=stretched_events,
                        window_ms=ms,
                        **result,
                    )
                )
    return rows


def summarize(rows):
    """Use the same bootstrap dates for every window, metric, and rate."""
    draws = seed_draws({"mawi": TEST})
    for (mode, ms), data in group(rows, "study", "window_ms").items():
        for rate in (*RATES, "all"):
            rates = RATES if rate == "all" else (rate,)
            subset = [r for r in data if r["service_pps"] in rates]
            counts = {
                field: sum(r[field] for r in subset if r["family"] == FAMILIES[0])
                for field in ("events", "stretched_events")
            }
            for row in contrasts(subset, draws, FIELDS, FIELDS, rates=rates):
                if row["workload"] == "mawi":
                    yield dict(study=mode, service_pps=rate, window_ms=ms, **counts, **row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    root = args.directory
    folder = root / "mawi"
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(folder, cfg, grid_factory=candidates)
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [
            pool.submit(score_date, folder, cfg, plans[rate], rate, date)
            for rate in RATES
            for date in TEST
        ]
        rows = [r for job in jobs for r in job.result()]
    write_csv(root / "paired.csv", rows)
    write_csv(root / "summary.csv", summarize(rows))


if __name__ == "__main__":
    main()
