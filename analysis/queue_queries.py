"""Score depth-threshold queries on the joint replay and paired T1 deployments."""

import argparse
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from math import fsum
from statistics import fmean

import yaml

from analysis.applicability import frozen_runs, labeled_trace
from analysis.baselines import WORKLOADS
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES
from analysis.gap_model import group
from analysis.generalization import average, paired_interval
from analysis.joint import SEEDS, assignments
from analysis.online import seed_draws
from analysis.reconstruction import event_windows
from analysis.shapes import expectation
from analysis.window_tuning import candidates
from control.generate_p4_params import ROOT
from experiments.refined import SEEDS as DEPLOYED_SEEDS
from experiments.transfer import RATES

WINDOWS = (50, 10)
METRICS = ("actual", "estimated", "miss", "false_high", "wrong", "share_error")


def threshold_scores(pairs, capacity):
    """Classify each departure and measure the absolute share error within one event."""
    n = len(pairs)
    if not n:
        raise ValueError("empty query window")
    counts = Counter()
    misses = Counter()
    false_highs = Counter()
    for q, estimate in pairs:
        counts[q] += 1
        # The two classifications disagree on exactly the levels in (min, max].
        if q > estimate:
            misses.update(range(estimate + 1, q + 1))
        elif q < estimate:
            false_highs.update(range(q + 1, estimate + 1))
    high = n
    for level in range(1, capacity + 1):
        high -= counts[level - 1]
        miss, false = misses[level], false_highs[level]
        yield level, dict(
            actual=high / n,
            estimated=(high - miss + false) / n,
            miss=miss / n,
            false_high=false / n,
            wrong=(miss + false) / n,
            share_error=abs(false - miss) / n,
        )


def event_levels(points, queue):
    """Score every threshold at each crossing, retaining reports across windows."""
    held = []
    estimate = None
    for point in points:
        if point.sample is not None:
            estimate = point.sample
        if estimate is None:
            raise ValueError("missing initial queue report")
        held.append(estimate)

    for crossing, ms, window in event_windows(points, queue, WINDOWS, include_same_us=True):
        pairs = [(p.qdepth, held[p.port_seq - 1]) for p, _ in window]
        yield crossing.port_seq, ms, dict(threshold_scores(pairs, queue["capacity_packets"]))


def run_scores(points, kinds, patterns, queue):
    """Retain the last report across window boundaries and average patterns equally."""
    windows = defaultdict(list)
    for seq, ms, levels in event_levels(points, queue):
        windows[ms, kinds[seq - 1]].append(levels)
    scores = {}
    for level in range(1, queue["capacity_packets"] + 1):
        for ms in WINDOWS:
            means = []
            for kind in patterns:
                events = windows[ms, kind]
                if not events:
                    raise ValueError(f"missing crossing for {kind}")
                means.append(average([event[level] for event in events]))
            scores[ms, level] = average(means)
        scores["joint", level] = average([scores[ms, level] for ms in WINDOWS])
    return scores, sum(len(windows[50, kind]) for kind in patterns)


def replay_scores(path, cfg, rate, plans, patterns):
    """Mix completed event scores, keeping the absolute value inside the expectation."""
    _, kinds, runs = frozen_runs(path, cfg, rate, plans)
    scores = {}
    for policy, run in runs.items():
        scores[policy], events = run_scores(run.points, kinds, patterns, cfg["queue"])
    reference = next(iter(scores.values()))
    for key in reference:
        values = {p: metrics[key] for p, metrics in scores.items()}
        for family in FAMILIES:
            result = expectation(values, plans[family])
            # The actual share on this fixed trace is common to all samplers.
            result["actual"] = reference[key]["actual"]
            yield family, events, key, result


def cell_scores(joint, deployed, workload, rate, groups, cfg):
    patterns = WORKLOADS[workload][2]
    folder = joint / workload
    all_plans = load_plans(folder, cfg, grid_factory=candidates)[rate]
    plans = {f: all_plans["matched-50", f] for f in FAMILIES}
    for active in FAMILIES:
        for seed in groups[workload, rate, active]:
            path = folder / str(rate) / active / f"test-{seed}"
            for family, n, (ms, level), values in replay_scores(
                path, cfg, rate, plans, patterns
            ):
                yield dict(
                    study="replay",
                    seed=seed,
                    family=family,
                    events=n,
                    window_ms=ms,
                    threshold=level,
                    **values,
                )
        for seed in DEPLOYED_SEEDS[workload]:
            path = deployed / workload / str(rate) / active / f"test-{seed}"
            trace, kinds = labeled_trace(path)
            scores, n = run_scores(trace.bottleneck, kinds, patterns, cfg["queue"])
            for (ms, level), values in scores.items():
                yield dict(
                    study="deployed",
                    seed=seed,
                    family=active,
                    events=n,
                    window_ms=ms,
                    threshold=level,
                    **values,
                )


def collect_cell(joint, deployed, workload, rate, groups, cfg):
    scores = cell_scores(joint, deployed, workload, rate, groups, cfg)
    rows = [dict(workload=workload, service_pps=rate, **r) for r in scores]
    print(f"Scored {workload} at {rate}", flush=True)
    return rows


def collect(joint, deployed, cfg, workers):
    groups = assignments(joint)
    with ProcessPoolExecutor(workers) as pool:
        jobs = [
            pool.submit(collect_cell, joint, deployed, name, rate, groups, cfg)
            for name in WORKLOADS
            for rate in RATES
        ]
        return [row for job in jobs for row in job.result()]


def paired_means(data, metrics, rates=RATES):
    """Average the selected rates within a seed before resampling the paired outcomes."""
    result = defaultdict(dict)
    for (name, seed, family), rows in group(data, "workload", "seed", "family").items():
        if sorted(r["service_pps"] for r in rows) != list(rates):
            raise ValueError("expected one run per rate")
        result[name, seed][family] = {k: fmean(r[k] for r in rows) for k in metrics}
    return result


def contrasts(data, draws, intervals, metrics=METRICS, *, rates=RATES):
    paired = paired_means(data, metrics, rates)
    for metric in metrics:
        outcomes = {}
        for name, samples in draws.items():
            values = {s: pair for (w, s), pair in paired.items() if w == name}
            p, d = [fmean(row[f][metric] for row in values.values()) for f in FAMILIES]
            gaps = {
                s: row["ratelevel"][metric] - row["gated"][metric] for s, row in values.items()
            }
            boot = []
            if metric in intervals:
                if any(gaps.values()):
                    boot = [fmean(gaps[s] for s in sample) for sample in samples]
                else:
                    boot = [0.0] * len(samples)
            outcomes[name] = (p, d, boot)
        outcomes["all"] = (
            fmean(p for p, _, _ in outcomes.values()),
            fmean(d for _, d, _ in outcomes.values()),
            [fmean(t) for t in zip(*(b for _, _, b in outcomes.values()), strict=True)],
        )
        for name, (p, d, boot) in outcomes.items():
            gap = (
                paired_interval([d - p, *boot])
                if boot
                else dict(difference=d - p, lo95=None, hi95=None)
            )
            yield dict(workload=name, metric=metric, gated=p, ratelevel=d, **gap)


def summarize(rows, release, draws):
    for (study, ms, level), data in group(rows, "study", "window_ms", "threshold").items():
        intervals = ("wrong", "share_error") if ms == "joint" else ()
        if level == release:
            intervals = METRICS
        for row in contrasts(data, draws[study], intervals):
            yield dict(study=study, window_ms=ms, threshold=level, **row)


def band_totals(errors, release, crossing):
    """Sum misclassification rates across levels to recover MAE in packets."""
    terms = {"lower": [], "upper": [], "remaining": []}
    for level, wrong in errors:
        band = "lower" if level < release else "upper" if level < crossing else "remaining"
        terms[band].append(wrong)
    values = {name: fsum(parts) for name, parts in terms.items()}
    return dict(**values, mae=fsum(x for parts in terms.values() for x in parts))


def split_levels(rows, release, crossing):
    """Partition each seed's MAE before bootstrapping the paired contributions."""
    keys = ("study", "workload", "seed", "service_pps", "family", "window_ms")
    for key, data in group(rows, *keys).items():
        errors = ((row["threshold"], row["wrong"]) for row in data)
        yield dict(zip(keys, key), **band_totals(errors, release, crossing))


def contributions(rows, queue, draws):
    parts = split_levels(
        rows, queue["release_threshold_packets"], queue["event_threshold_packets"]
    )
    metrics = ("lower", "upper", "remaining", "mae")
    for (study, ms), data in group(parts, "study", "window_ms").items():
        for row in contrasts(data, draws[study], metrics, metrics):
            yield dict(study=study, window_ms=ms, **row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("joint", type=Path, help="joint experiment with frozen matched plans")
    parser.add_argument(
        "deployed", type=Path, help="paired deployments of the refined settings"
    )
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    output = Path(tempfile.mkdtemp(prefix="queue-queries-", dir=ROOT / "build"))
    print(output, flush=True)
    rows = collect(args.joint, args.deployed, cfg, args.workers)
    write_csv(output / "seeds.csv", rows)
    draws = {"replay": seed_draws(SEEDS), "deployed": seed_draws(DEPLOYED_SEEDS)}
    queue = cfg["queue"]
    write_csv(output / "contributions.csv", contributions(rows, queue, draws))
    write_csv(
        output / "summary.csv", summarize(rows, queue["release_threshold_packets"], draws)
    )


if __name__ == "__main__":
    main()
