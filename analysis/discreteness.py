"""Account for the change from whole-run mixtures to one reporting setting."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.applicability import account, frozen_runs, prior_errors, split_window
from analysis.baselines import BUDGETS, WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.diagnosis import SEGMENTS, STATES
from analysis.floor import load_plans
from analysis.frontier import FAMILIES, frontier, weights
from analysis.generalization import pooled
from analysis.joint import SEEDS, assignments, by_workload, query_points
from analysis.reconstruction import event_windows
from analysis.shapes import expectation
from analysis.window_tuning import candidates, objectives
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

STEPS = {
    "unused": ("reduced", "cap"),
    "discrete": ("single", "reduced"),
    "change": ("single", "cap"),
}


def alternatives(points, budgets=BUDGETS):
    """Place an intermediate mixture at this family's single-setting tuning cost."""
    hull = frontier(points)
    for budget in budgets:
        best = min(
            (p for p in points if p.cost <= budget), key=lambda p: (p.mae, p.cost, p.label)
        )
        yield f"cap-{budget:.2f}", weights(hull, budget)
        yield f"reduced-{budget:.2f}", weights(hull, best.cost)
        yield f"single-{budget:.2f}", [(best, 1.0)]


def freeze(tuning, previous, output):
    scores = objectives(tuning)
    with (previous / "plans.csv").open(newline="") as stream:
        original = [r for r in csv.DictReader(stream) if r["plan"] == "matched-50"]
    rows = []
    for rate in RATES:
        local = {
            f: query_points({ms: scores[rate, ms, f] for ms in (50, 10)}, 50) for f in FAMILIES
        }
        plans = {f: dict(alternatives(points)) for f, points in local.items()}
        for family in FAMILIES:
            index = {p.label: p for p in local[family]}
            plans[family]["matched"] = [
                (index[r["policy"]], float(r["probability"]))
                for r in original
                if int(r["service_pps"]) == rate and r["family"] == family
            ]
            hull = frontier(local[family])
            for owner in FAMILIES:
                target = plans[owner]["single-1.00"][0][0].cost
                plans[family][f"both-{owner}"] = weights(hull, target)
            for plan, pair in plans[family].items():
                for p, prob in pair:
                    rows.append(
                        dict(
                            service_pps=rate,
                            plan=plan,
                            family=family,
                            policy=p.label,
                            probability=prob,
                            tune_cost=p.cost,
                            tune_mae=p.mae,
                        )
                    )
    write_csv(output / "plans.csv", rows)


def event_metrics(run, prior, segments):
    """Score both queries, counting a physical report only once in the 50 ms window."""
    n = sum(map(len, segments.values()))
    short = len(segments["last10"])
    if not short:
        raise ValueError("empty 10 ms window")
    values = {"mae50": 0, "mae10": 0}
    for segment, indices in segments.items():
        part = account(run, prior, indices, 1)
        error = part["under"] + part["over"]
        values["mae50"] += error / n
        factor = 0.5 / n
        if segment == "last10":
            values["mae10"] = error / short
            factor += 0.5 / short
        values[segment] = error * factor
        for state in STATES:
            key = f"{segment}_{state}"
            values[key + "_samples"] = part[state + "_samples"]
            for field in ("under", "over"):
                values[f"{key}_{field}"] = factor * part[f"{state}_{field}"]
    values["joint"] = (values["mae50"] + values["mae10"]) / 2
    return values


def contrasts(estimates):
    """Compute differences on the same seed before averaging or resampling."""
    for family in FAMILIES:
        for budget in BUDGETS:
            for name, (after, before) in STEPS.items():
                a = estimates[f"{after}-{budget:.2f}", family]
                b = estimates[f"{before}-{budget:.2f}", family]
                yield (f"{name}-{budget:.2f}", family), {k: a[k] - b[k] for k in a}
        # Average the two paths through a shared cost, taking each policy's
        # single-setting spend as the common target in turn.
        full = estimates["cap-1.00", family]
        own = estimates["reduced-1.00", family]
        shared = {
            k: fmean(estimates[f"both-{owner}", family][k] for owner in FAMILIES) for k in full
        }
        yield ("sensitivity", family), {k: shared[k] - full[k] for k in full}
        yield ("allocation", family), {k: own[k] - shared[k] for k in full}


def trace_scores(directory, cfg, rate, plans, costs, patterns, effects=contrasts):
    trace, kinds, runs = frozen_runs(directory, cfg, rate, plans)
    windows = defaultdict(list)
    for crossing, _, points in event_windows(
        trace.bottleneck, cfg["queue"], (50,), include_same_us=True
    ):
        windows[kinds[crossing.port_seq - 1]].append(split_window(crossing, points))
    if set(windows) != set(patterns):
        raise ValueError(f"incomplete pattern coverage in {directory}")
    metrics = {}
    for policy, run in runs.items():
        prior = prior_errors(run)
        groups = [[event_metrics(run, prior, ix) for ix in group] for group in windows.values()]
        metrics[policy] = {
            k: fmean(fmean(e[k] for e in group) for group in groups) for k in groups[0][0]
        }
        metrics[policy].update(
            cost=100 * sum(run.extra_bytes) / trace.original_bytes,
            tune_cost=costs[policy.label],
        )
    estimates = {key: expectation(metrics, pair) for key, pair in plans.items()}
    if effects is not None:
        estimates.update(effects(estimates))
    return sum(map(len, windows.values())), estimates


def replay_cell(folder, source, name, rate, groups, grid_factory=candidates, effects=contrasts):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    plans = load_plans(folder, cfg, grid_factory=grid_factory)[rate]
    with (folder / "plans.csv").open(newline="") as stream:
        costs = {
            r["policy"]: float(r["tune_cost"])
            for r in csv.DictReader(stream)
            if int(r["service_pps"]) == rate
        }
    rows = []
    for active in FAMILIES:
        for seed in sorted(groups[name, rate, active]):
            directory = source / name / str(rate) / active / f"test-{seed}"
            events, estimates = trace_scores(
                directory, cfg, rate, plans, costs, WORKLOADS[name][2], effects
            )
            for (plan, family), values in estimates.items():
                rows.append(
                    dict(
                        service_pps=rate,
                        seed=seed,
                        kind="all",
                        events=events,
                        plan=plan,
                        family=family,
                        **values,
                    )
                )
    return rows


def analyze(tuning, source, root, workers):
    for name in WORKLOADS:
        (root / name).mkdir()
        freeze(tuning / name, source / name, root / name)
    replay_plans(root, source, workers, candidates, contrasts)


def replay_plans(root, source, workers, grid_factory, effects):
    """Score frozen joint plans and paired contrasts on the same scheduled runs."""
    groups = assignments(source)
    scores = {}
    with ProcessPoolExecutor(workers) as pool:
        jobs = {
            name: [
                pool.submit(
                    replay_cell, root / name, source, name, r, groups, grid_factory, effects
                )
                for r in RATES
            ]
            for name in WORKLOADS
        }
        for name, tasks in jobs.items():
            rows = [row for task in tasks for row in task.result()]
            rows.extend(list(pooled(rows)))
            write_csv(root / name / "seeds.csv", rows)
            scores[name] = rows
    write_csv(root / "conditions.csv", by_workload(scores))
    means, gaps = aggregate(
        scores, test_seeds=SEEDS, extra_metrics=["joint", "mae10", *SEGMENTS]
    )
    write_csv(root / "summary.csv", means)
    write_csv(root / "differences.csv", gaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuning", type=Path, help="window tuning directory")
    parser.add_argument("runs", type=Path, help="joint experiment directory")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="discreteness-", dir=ROOT / "build"))
    print(root, flush=True)
    analyze(args.tuning, args.runs, root, args.workers)


if __name__ == "__main__":
    main()
