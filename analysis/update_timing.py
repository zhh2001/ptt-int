"""Compare periodic growth, periodic depth and per-departure depth on paired traces."""

import argparse
import csv
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from pathlib import Path
from statistics import fmean

import yaml

from analysis import online
from analysis.baselines import WORKLOADS
from analysis.compare import write_csv
from analysis.diagnosis import SEGMENTS, STATES
from analysis.discreteness import trace_scores
from analysis.gap_model import group
from analysis.immediate import variants
from analysis.specialist_ties import captures
from control.generate_p4_params import ROOT
from experiments.immediate import FAMILIES, RATES, SEEDS

SAMPLERS = ("prompt", "epoch", "instant")
# The two intermediate gaps sum to the deployed policy contrast on fixed traces.
CONTRASTS = (("epoch", "prompt"), ("instant", "epoch"), ("instant", "prompt"))
PLANS = {("single-50", f) for f in SAMPLERS} | set(product(("single-0", "single-100"), FAMILIES))
FIELDS = ("under", "over", "samples")


def settings(folder, grid, rate):
    """Read joint settings for all three samplers and specialists for the two deployments."""
    plans, costs = {}, {}
    with (folder / "plans.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["plan"], row["family"]
            if int(row["service_pps"]) != rate or key not in PLANS:
                continue
            policy = grid[row["policy"]]
            if policy.name != row["family"] or key in plans or float(row["probability"]) != 1:
                raise ValueError(f"expected one setting for {key} at {rate}")
            plans[key] = {policy: 1.0}
            costs[policy.label] = float(row["tune_cost"])
    if set(plans) != PLANS:
        raise ValueError(f"missing single setting in {folder} at {rate}")
    return plans, costs


def totals(values):
    """Keep error in units of joint MAE and reports in physical counts per event."""
    result = {}
    for field in FIELDS:
        for segment in SEGMENTS:
            result[f"{segment}_{field}"] = sum(
                values[f"{segment}_{state}_{field}"] for state in STATES
            )
        result[field] = sum(result[f"{s}_{field}"] for s in SEGMENTS)
    return result


def sharing(joint, long, short):
    """Only the last segment includes a contribution from the short specialist."""
    result = {}
    for segment in SEGMENTS:
        separate = long[segment]
        if segment == "last10":
            # Replace half the long specialist's 10 ms MAE with the short specialist's.
            separate += (short["mae10"] - long["mae10"]) / 2
        result[f"{segment}_separate"] = separate
        result[f"{segment}_extra"] = joint[segment] - separate
    result["separate"] = (long["mae50"] + short["mae10"]) / 2
    result["extra"] = joint["joint"] - result["separate"]
    return result


def replay_cell(tuning, runs, name, rate):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    plans, costs = settings(tuning / name, {p.label: p for p in variants(cfg)}, rate)
    traces, references = [], []
    for folder, seed, deployed in captures(runs, name, rate):
        count, scores = trace_scores(
            folder, cfg, rate, plans, costs, WORKLOADS[name][2], effects=None
        )
        for sampler in SAMPLERS:
            key = "single-50", sampler
            meta = dict(
                workload=name,
                service_pps=rate,
                seed=seed,
                deployed=deployed,
                sampler=sampler,
                policy=next(iter(plans[key])).label,
                events=count,
            )
            joint = scores[key]
            traces.append({**meta, **joint, **totals(joint)})
            if sampler in FAMILIES:
                long, short = scores["single-0", sampler], scores["single-100", sampler]
                references.append({**meta, **sharing(joint, long, short)})
    return traces, references


def paired_means(rows, samplers=SAMPLERS):
    """Hold the seed and rate fixed and average over the two collection policies."""
    for key, data in group(rows, *online.PAIR).items():
        index = {(r["sampler"], r["deployed"]): r for r in data}
        if len(index) != len(data) or set(index) != set(product(samplers, FAMILIES)):
            raise ValueError(f"incomplete or duplicate sampler pair for {key}")
        for sampler in samplers:
            pair = [index[sampler, deployed] for deployed in FAMILIES]
            if pair[0]["policy"] != pair[1]["policy"]:
                raise ValueError(f"setting changed between traces for {key}")
            exclude = {*online.PAIR, "deployed", "sampler", "policy", "events"}
            yield {
                **dict(zip(online.PAIR, key, strict=True)),
                "sampler": sampler,
                **{k: fmean(r[k] for r in pair) for k in pair[0] if k not in exclude},
            }


def summarize(pairs, contrasts=CONTRASTS, seeds=SEEDS):
    """Resample paired seed differences with all service rates kept together."""
    draws = online.seed_draws(seeds)
    for name, rate, data in online.summary_cells(pairs):
        grouped = group(data, *online.PAIR)
        metrics = [k for k in data[0] if k not in (*online.PAIR, "sampler")]
        for left, right in contrasts:
            gaps = []
            for key, rows in grouped.items():
                scores = {r["sampler"]: r for r in rows}
                gap = dict(zip(online.PAIR, key, strict=True))
                gap.update({m: scores[left][m] - scores[right][m] for m in metrics})
                gaps.append(gap)
            groups = group(gaps, "workload", "seed")
            for metric in metrics:
                yield {
                    "workload": name,
                    "service_pps": rate,
                    "pairs": len(gaps),
                    "left": left,
                    "right": right,
                    "metric": metric,
                    "left_mean": fmean(r[metric] for r in data if r["sampler"] == left),
                    "right_mean": fmean(r[metric] for r in data if r["sampler"] == right),
                    **online.seed_interval(gaps, groups, name, metric, draws),
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuning", type=Path, help="state update comparison with frozen plans")
    parser.add_argument("runs", type=Path, help="paired immediate-recovery deployment runs")
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [
            pool.submit(replay_cell, args.tuning, args.runs, name, rate)
            for name, rate in product(SEEDS, RATES)
        ]
        results = [job.result() for job in jobs]
    traces = [row for batch, _ in results for row in batch]
    references = [row for _, batch in results for row in batch]
    pairs = list(paired_means(traces))
    write_csv(args.output / "traces.csv", traces)
    write_csv(args.output / "pairs.csv", pairs)
    write_csv(args.output / "sharing-traces.csv", references)
    shared = list(paired_means(references, FAMILIES))
    write_csv(args.output / "sharing.csv", summarize(shared, [("instant", "prompt")]))
    write_csv(args.output / "summary.csv", summarize(pairs))


if __name__ == "__main__":
    main()
