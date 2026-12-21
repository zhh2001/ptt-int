"""Explain frozen predictive and depth sampling errors at individual dequeues."""

import argparse
import csv
import random
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import pairwise
from math import isclose
from pathlib import Path
from statistics import fmean, pstdev

import yaml

from analysis.baselines import WORKLOADS, grid
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.diagnosis import FAMILIES, SEGMENTS, STATES
from analysis.floor import load_plans
from analysis.gap_model import EVENT, group, mean, validate, validation_scores, weights
from analysis.generalization import paired_interval
from analysis.reconstruction import CLOCK_MASK, event_windows
from analysis.replay import load_trace, replay
from analysis.shapes import expectation
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

MODES = ("mixture", "single")


def split_window(crossing, window):
    """Return zero-based indices, with ties assigned to the shorter window."""
    indices = {s: [] for s in SEGMENTS}
    for p, _ in window:
        age = (crossing.egress_ts_us - p.egress_ts_us) & CLOCK_MASK
        segment = "first25" if age > 25000 else "next15" if age > 10000 else "last10"
        indices[segment].append(p.port_seq - 1)
    return indices


def changes(points, indices):
    """Use adjacent departures inside the segment, excluding the crossing itself."""
    delta = [points[j].qdepth - points[i].qdepth for i, j in pairwise(indices)]
    return {"growth": fmean(delta), "volatility": pstdev(delta)}


def prior_errors(run):
    """Track the signed error before this packet's decision across the entire run."""
    previous = None
    errors = []
    for p in run.points:
        if previous is None and p.sample is None:
            raise ValueError("missing initial queue report")
        errors.append(0 if previous is None else p.qdepth - previous)
        if p.sample is not None:
            previous = p.sample
    return errors


def account(run, prior, indices, denominator):
    """Normalize every error term by the full event window, leaving counts unscaled."""
    fields = ("carry", "corrected", "under", "over")
    totals = dict.fromkeys(fields + ("samples",), 0)
    for state in STATES:
        for field in fields + ("samples",):
            totals[f"{state}_{field}"] = 0
    for i in indices:
        signed = prior[i]
        sampled = run.points[i].sample is not None
        state = STATES[run.states[i]]
        for prefix in ("", state + "_"):
            totals[prefix + "carry"] += abs(signed)
            if sampled:
                totals[prefix + "samples"] += 1
                totals[prefix + "corrected"] += abs(signed)
            else:
                totals[prefix + ("under" if signed > 0 else "over")] += abs(signed)
    return {
        k: v if k.endswith("samples") else v / denominator for k, v in totals.items()
    }


def labeled_trace(directory):
    """Attach the scheduled traffic pattern to each T1 packet in order."""
    trace = load_trace(directory)
    with (directory / "trains.csv").open(newline="") as stream:
        kinds = [
            r["kind"] for r in csv.DictReader(stream) for _ in range(int(r["count"]))
        ]
    return trace, kinds


def frozen_runs(directory, cfg, rate, plans):
    """Replay each distinct setting once, keeping the full pre-window history."""
    trace, kinds = labeled_trace(directory)
    runs = {}
    for choices in plans.values():
        for policy in choices:
            if policy not in runs:
                runs[policy] = replay(trace, policy, sampler_config(cfg, rate, policy))
    return trace, kinds, runs


def trace_rows(directory, cfg, rate, plans, workload, seed):
    trace, kinds, runs = frozen_runs(directory, cfg, rate, plans)
    prior = {p: prior_errors(run) for p, run in runs.items()}
    for crossing, _, window in event_windows(
        trace.bottleneck, cfg["queue"], (50,), include_same_us=True
    ):
        for segment, indices in split_window(crossing, window).items():
            keys = {
                "workload": workload,
                "seed": seed,
                "service_pps": rate,
                "kind": kinds[crossing.port_seq - 1],
                "seq": crossing.port_seq,
                "segment": segment,
                "points": len(indices),
                "window_points": len(window),
                **changes(trace.bottleneck, indices),
            }
            metrics = {
                p: account(run, prior[p], indices, len(window)) for p, run in runs.items()
            }
            for mode in MODES:
                row = {"mode": mode, **keys}
                for family in FAMILIES:
                    values = expectation(metrics, plans[mode, family])
                    row.update({family + "_" + k: v for k, v in values.items()})
                row["carry_gap"] = row["ratelevel_carry"] - row["gated_carry"]
                row["correction_gain"] = (
                    row["gated_corrected"] - row["ratelevel_corrected"]
                )
                row["gap"] = row["carry_gap"] + row["correction_gain"]
                yield row


def collect(source, cfg, rate, frozen, workload, row_factory):
    plans = {(m, f): frozen[m + "-1.00", f] for m in MODES for f in FAMILIES}
    return [
        row
        for seed in WORKLOADS[workload][1]
        for row in row_factory(
            source / str(rate) / f"test-{seed}", cfg, rate, plans, workload, seed
        )
    ]


def check_scores(folder, rows):
    """Tie each seed, traffic pattern and rate to both frozen 50 ms scores."""
    scores = defaultdict(list)
    for r in rows:
        for family in FAMILIES:
            key = r["mode"] + "-1.00", family, r["service_pps"], r["seed"], r["kind"]
            scores[key].append(r[family + "_under"] + r[family + "_over"])
    with (folder / "seeds.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            if r["service_pps"] == "all":
                continue
            key = (
                r["plan"],
                r["family"],
                int(r["service_pps"]),
                int(r["seed"]),
                r["kind"],
            )
            if key in scores:
                values = scores.pop(key)
                n = int(r["events"])
                if len(values) != len(SEGMENTS) * n or not isclose(
                    sum(values) / n, float(r["mae50"]), abs_tol=1e-12
                ):
                    raise ValueError(f"frozen error mismatch at {key}")
    if scores:
        raise ValueError(f"missing frozen score at {next(iter(scores))}")


def extract(baselines, sources, row_factory=trace_rows):
    jobs = {}
    with ProcessPoolExecutor(max_workers=9) as pool:
        for workload, source in sources.items():
            cfg = yaml.safe_load((source / "config.yaml").read_text())
            plans = load_plans(baselines / workload, cfg, grid_factory=grid)
            for rate in RATES:
                jobs[workload, rate] = pool.submit(
                    collect, source, cfg, rate, plans[rate], workload, row_factory
                )
        for workload in sources:
            rows = [r for rate in RATES for r in jobs[workload, rate].result()]
            check_scores(baselines / workload, (r for r in rows if r["segment"] in SEGMENTS))
            yield from rows


def summarize(rows):
    for (mode, segment), data in group(rows, "mode", "segment").items():
        groups = group(data, "workload", "service_pps", "kind")
        for r in data:
            groups[r["workload"], r["service_pps"], "all"].append(r)
            groups[r["workload"], "all", "all"].append(r)
        groups["all", "all", "all"] = data
        metrics = [k for k in data[0] if k not in (*EVENT, "mode", "segment")]
        for (workload, rate, kind), subset in groups.items():
            mass = weights(subset)
            yield {
                "mode": mode,
                "segment": segment,
                "workload": workload,
                "service_pps": rate,
                "kind": kind,
                "events": len(subset),
                **{k: mean((r[k] for r in subset), mass) for k in metrics},
            }


def intervals(rows):
    """Resample whole seeds within each workload for the observed segment gaps."""
    rng = random.Random(2027)
    draws = {
        w: [rng.choices(seeds, k=len(seeds)) for _ in range(5000)]
        for w, (_, seeds, _) in WORKLOADS.items()
    }
    for (mode, segment), data in group(rows, "mode", "segment").items():
        strata = []
        for (workload,), subset in group(data, "workload").items():
            gaps = {
                seed: mean((r["gap"] for r in events), weights(events))
                for (seed,), events in group(subset, "seed").items()
            }
            values = [fmean(gaps.values())] + [
                fmean(gaps[s] for s in draw) for draw in draws[workload]
            ]
            strata.append(values)
            yield {
                "mode": mode,
                "segment": segment,
                "workload": workload,
                **paired_interval(values),
            }
        overall = [fmean(vals) for vals in zip(*strata, strict=True)]
        yield {
            "mode": mode,
            "segment": segment,
            "workload": "all",
            **paired_interval(overall),
        }


def analyze(root, rows):
    write_csv(root / "segments.csv", rows)
    write_csv(root / "summary.csv", summarize(rows))
    write_csv(root / "intervals.csv", intervals(rows))
    coefficients, predictions = validate(rows)
    write_csv(root / "coefficients.csv", coefficients)
    write_csv(root / "predictions.csv", predictions)
    write_csv(root / "validation.csv", validation_scores(predictions))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    parser.add_argument("--holds", type=Path, required=True)
    parser.add_argument("--retune", type=Path, required=True)
    parser.add_argument("--hybrid", type=Path, required=True)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="applicability-", dir=ROOT / "build"))
    print(root, flush=True)
    sources = {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid}
    analyze(root, list(extract(args.baselines, sources)))


if __name__ == "__main__":
    main()
