"""Test a QUIET-only instantaneous growth trigger against frozen T1 controls."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.baselines import WORKLOADS, aggregate, selections
from analysis.baselines import grid as baseline_grid
from analysis.budgets import candidates, sampler_config
from analysis.compare import write_csv
from analysis.floor import load_plans, tune, tuning_points
from analysis.generalization import pooled, write_tables
from analysis.reconstruction import CLOCK_MASK, event_windows
from analysis.replay import Policy, load_trace, replay
from analysis.shapes import expectation
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

CONTROLS = ("gated", "ratelevel")
PAIRS = tuple((name, "fast") for name in CONTROLS)
PLANS = ("mixture-1.00", "single-1.00")


def fast_grid(cfg):
    for p in candidates(cfg):
        if p.name == "gated":
            yield Policy("fast", p.args)


def options(cfg):
    yield from fast_grid(cfg)
    yield from baseline_grid(cfg)


def tune_all(root, sources, workers):
    for workload, (seeds, _, _) in WORKLOADS.items():
        folder = root / workload
        folder.mkdir()
        tune(sources[workload], folder, workers, seeds=seeds, grid_factory=fast_grid)


def freeze(folder, baseline):
    with (baseline / "plans.csv").open(newline="") as stream:
        rows = [
            r
            for r in csv.DictReader(stream)
            if r["family"] in CONTROLS and r["plan"] in PLANS
        ]
    scores = tuning_points(folder)
    for rate in RATES:
        for mode, chosen in selections(scores[rate, "fast"], 1.0):
            for point, probability in chosen:
                rows.append(
                    {
                        "service_pps": rate,
                        "plan": f"{mode}-1.00",
                        "family": "fast",
                        "policy": point.label,
                        "probability": probability,
                        "tune_cost": point.cost,
                        "tune_mae": point.mae,
                    }
                )
    write_csv(folder / "plans.csv", rows)


def score(run, trains, queue, original_bytes):
    """Keep segment contributions additive and charge bytes to the sending episode."""
    labels = []
    cost, miss, events = defaultdict(int), defaultdict(int), defaultdict(list)
    for train in trains:
        kind = train["kind"]
        start = int(train["first_seq"]) - 1
        end = start + int(train["count"])
        labels.extend([kind] * int(train["count"]))
        extra = sum(run.extra_bytes[start:end])
        cost[kind] += extra
        if (
            max(p.qdepth for p in run.points[start:end])
            < queue["event_threshold_packets"]
        ):
            miss[kind] += extra
    if len(labels) != len(run.points) or len({labels.count(k) for k in cost}) != 1:
        raise ValueError("expected equal traffic volumes across patterns")
    signed = []
    estimate = None
    for point in run.points:
        if point.sample is not None:
            estimate = point.sample
        signed.append(point.qdepth - estimate)
    for crossing, _, window in event_windows(
        run.points, queue, (50,), include_same_us=True
    ):
        early, late = [], []
        for p, _ in window:
            age = (crossing.egress_ts_us - p.egress_ts_us) & CLOCK_MASK
            (early if age > 10000 else late).append(p.port_seq - 1)
        n = len(window)
        early_error = sum(abs(signed[i]) for i in early)
        late_error = sum(abs(signed[i]) for i in late)
        events[labels[crossing.port_seq - 1]].append(
            {
                "mae50": (early_error + late_error) / n,
                "early": early_error / n,
                "early_under": sum(max(0, signed[i]) for i in early) / n,
                "quiet_under": sum(
                    max(0, signed[i]) for i in early if run.states[i] == 0
                )
                / n,
                "early_watch": sum(
                    run.states[i] == 1 and run.points[i].sample is not None
                    for i in early
                ),
                "last10": late_error / n,
                "mae10": late_error / len(late),
            }
        )
    scale = 100 * len(cost) / original_bytes
    return {
        kind: {
            "cost": scale * cost[kind],
            "extra_bytes": cost[kind],
            "miss": scale * miss[kind],
            "miss_bytes": miss[kind],
            **{k: fmean(row[k] for row in rows) for k in rows[0]},
        }
        for kind, rows in events.items()
    }, {kind: len(rows) for kind, rows in events.items()}


def collect(source, cfg, rate, plans, seeds, kinds):
    rows = []
    for seed in seeds:
        path = source / str(rate) / f"test-{seed}"
        with (path / "trains.csv").open(newline="") as stream:
            trains = list(csv.DictReader(stream))
        trace = load_trace(path)
        metrics = {}
        for policy in sorted(set().union(*plans.values())):
            run = replay(trace, policy, sampler_config(cfg, rate, policy))
            metrics[policy], counts = score(
                run, trains, cfg["queue"], trace.original_bytes
            )
        for kind in kinds:
            values = {p: result[kind] for p, result in metrics.items()}
            for (plan, family), probabilities in plans.items():
                rows.append(
                    {
                        "service_pps": rate,
                        "plan": plan,
                        "family": family,
                        "seed": seed,
                        "kind": kind,
                        "events": counts[kind],
                        **expectation(values, probabilities),
                    }
                )
    return rows


def evaluate(root, sources, pairs):
    """Replay the plans already written for each workload."""
    scores = {}
    with ProcessPoolExecutor(max_workers=9) as pool:
        jobs = {}
        for workload, source in sources.items():
            cfg = yaml.safe_load((source / "config.yaml").read_text())
            plans = load_plans(root / workload, cfg, grid_factory=options)
            _, seeds, kinds = WORKLOADS[workload]
            for rate in RATES:
                jobs[workload, rate] = pool.submit(
                    collect, source, cfg, rate, plans[rate], seeds, kinds
                )
        for workload, (_, seeds, kinds) in WORKLOADS.items():
            rows = [r for rate in RATES for r in jobs[workload, rate].result()]
            rows.extend(list(pooled(rows)))
            write_tables(root / workload, rows, seeds, pairs, kinds)
            scores[workload] = rows
    return scores


def compare(root, sources):
    scores = evaluate(root, sources, PAIRS)
    means, gaps = aggregate(
        scores,
        reference_family="fast",
        extra_metrics=(
            "early",
            "early_under",
            "quiet_under",
            "last10",
            "mae10",
            "miss",
        ),
    )
    write_csv(root / "summary.csv", means)
    write_csv(root / "differences.csv", gaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    for name in ("holds", "fanin", "retune", "batches", "hybrid"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="fast-watch-", dir=ROOT / "build"))
    print(root, flush=True)
    tune_all(
        root,
        {"holds": args.holds, "fanin": args.fanin, "batches": args.batches},
        args.workers,
    )
    for w in WORKLOADS:
        freeze(root / w, args.baselines / w)
    compare(root, {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid})


if __name__ == "__main__":
    main()
