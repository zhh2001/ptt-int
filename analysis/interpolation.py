"""Compare interpolation and last-value reconstruction on frozen joint reports."""

import argparse
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import pairwise
from pathlib import Path

import yaml

from analysis.applicability import frozen_runs
from analysis.baselines import WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES
from analysis.generalization import average, pooled
from analysis.joint import SEEDS, assignments, by_workload
from analysis.reconstruction import event_windows
from analysis.shapes import expectation
from analysis.window_tuning import candidates
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

MODES = ("matched", "cap", "single")


def estimates(points, start, stop):
    """Yield held and interpolated depths in [start, stop), excluding the crossing."""
    left = start
    while left >= 0 and points[left].sample is None:
        left -= 1
    if left < 0:
        raise ValueError("missing initial queue report")
    reports = [i for i in range(left, stop) if points[i].sample is not None]
    for a, b in pairwise([*reports, stop]):
        held = points[a].sample
        # The unbracketed suffix keeps the last observation, even if stop reports.
        delta = points[b].sample - held if b < stop else 0
        for i in range(max(a, start), b):
            yield held, held + delta * (i - a) / (b - a)


def window_loss(points, start, stop):
    if start >= stop:
        raise ValueError("empty reconstruction window")
    held = linear = exact = inexact = 0
    for i, (a, b) in enumerate(estimates(points, start, stop), start):
        previous = abs(points[i].qdepth - a)
        current = abs(points[i].qdepth - b)
        held += previous
        linear += current
        if previous == 0:
            exact += current
        else:
            inexact += current - previous
    # Both contributions use the full denominator so they add to the change in MAE.
    n = stop - start
    return {"held": held / n, "mae": linear / n, "exact": exact / n, "inexact": inexact / n}


def query_scores(values, long, short):
    """Use the same decoder on the shared schedule and both specialist schedules."""
    result = values.copy()
    for prefix, field in (("", "mae"), ("held_", "held")):
        joint = (values[field + "50"] + values[field + "10"]) / 2
        separate = (long[field + "50"] + short[field + "10"]) / 2
        result[prefix + "joint"] = joint
        result[prefix + "separate"] = separate
        result[prefix + "extra"] = joint - separate
    result["change"] = result["joint"] - result["held_joint"]
    for field in ("exact", "inexact"):
        result[field] = (values[field + "50"] + values[field + "10"]) / 2
    return result


def trace_scores(directory, cfg, rate, plans, patterns):
    trace, kinds, runs = frozen_runs(directory, cfg, rate, plans)
    windows = defaultdict(list)
    for crossing, ms, window in event_windows(
        trace.bottleneck, cfg["queue"], (50, 10), include_same_us=True
    ):
        stop = crossing.port_seq - 1
        windows[kinds[stop], ms].append((stop - len(window), stop))
    metrics = {}
    for policy, run in runs.items():
        metrics[policy] = {"cost": 100 * sum(run.extra_bytes) / trace.original_bytes}
        for ms in (50, 10):
            means = []
            for kind in patterns:
                spans = windows[kind, ms]
                if not spans:
                    raise ValueError(f"no crossing for {kind} in {directory}")
                means.append(average([window_loss(run.points, a, b) for a, b in spans]))
            metrics[policy].update({f"{k}{ms}": v for k, v in average(means).items()})
    scores = {key: expectation(metrics, pair) for key, pair in plans.items()}
    count = sum(len(windows[kind, 50]) for kind in patterns)
    for mode in MODES:
        for family in FAMILIES:
            choices = [scores[f"{mode}-{share}", family] for share in (50, 0, 100)]
            yield dict(plan=mode, family=family, events=count, **query_scores(*choices))


def replay_cell(source, workload, rate, groups):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    folder = source / workload
    all_plans = load_plans(folder, cfg, grid_factory=candidates)[rate]
    plans = {
        (name, family): all_plans[name, family]
        for mode in MODES
        for name in (f"{mode}-50", f"{mode}-0", f"{mode}-100")
        for family in FAMILIES
    }
    rows = []
    for active in FAMILIES:
        for seed in sorted(groups[workload, rate, active]):
            path = folder / str(rate) / active / f"test-{seed}"
            for row in trace_scores(path, cfg, rate, plans, WORKLOADS[workload][2]):
                rows.append(dict(service_pps=rate, seed=seed, kind="all", **row))
    return rows


def analyze(source, output, workers):
    groups = assignments(source)
    scores = {}
    with ProcessPoolExecutor(workers) as pool:
        jobs = {
            name: [pool.submit(replay_cell, source, name, rate, groups) for rate in RATES]
            for name in WORKLOADS
        }
        for name, tasks in jobs.items():
            rows = [r for task in tasks for r in task.result()]
            rows.extend(list(pooled(rows)))
            scores[name] = rows
    write_csv(output / "seeds.csv", (dict(workload=w, **r) for w in scores for r in scores[w]))
    write_csv(output / "conditions.csv", by_workload(scores))
    metrics = [
        "mae10",
        "joint",
        "separate",
        "extra",
        "held_joint",
        "held_separate",
        "held_extra",
        "change",
        "exact",
        "inexact",
    ]
    means, gaps = aggregate(scores, test_seeds=SEEDS, extra_metrics=metrics)
    write_csv(output / "summary.csv", means)
    write_csv(output / "differences.csv", gaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="completed joint experiment directory")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="interpolation-", dir=ROOT / "build"))
    print(output, flush=True)
    analyze(args.source, output, args.workers)


if __name__ == "__main__":
    main()
