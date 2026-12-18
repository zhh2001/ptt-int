"""Explain pre-crossing errors and link overhead on the frozen UDP batch traces."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import sampler_config
from analysis.compare import bootstrap_interval, timing, write_csv
from analysis.floor import load_plans
from analysis.reconstruction import CLOCK_MASK, reconstruction_errors
from analysis.replay import Sampler, link_bytes, load_trace, replay, replay_samplers
from analysis.shapes import expectation
from control.generate_p4_params import ROOT
from experiments.batches import KINDS, SEEDS
from experiments.transfer import RATES

FAMILIES = ("gated", "ratelevel")
SWAPS = ("quiet", "watch")
STATES = ("quiet", "watch", "burst")
BUCKETS = ("upstream", "before", "other", "miss")
SEGMENTS = ("first25", "next15", "last10")


def swapped_sampler(cfg, rate, port, recipient, donor, swap):
    """Replace only the requested rule, using port-specific trigger parameters."""
    s = Sampler(recipient, sampler_config(cfg, rate, recipient), port=port)
    other = Sampler(donor, sampler_config(cfg, rate, donor), port=port)
    if swap == "quiet":
        s.cfg["change"]["quiet_packets"] = other.cfg["change"]["quiet_packets"]
    elif swap == "watch":
        if other.fixed is None:
            s.fixed = (None, s.fixed[1])
            s.cfg["predictor"] = dict(
                s.cfg["predictor"], far_horizon=other.cfg["predictor"]["far_horizon"]
            )
        else:
            s.fixed = (other.fixed[0], None)
    else:
        raise ValueError(f"unknown swap {swap}")
    return s


def average(rows):
    return {k: fmean(r[k] for r in rows) for k in rows[0]}


def event_metrics(run, errors, start, crossing):
    """Use the full causal history even when the time window spans an episode boundary."""
    now = run.points[crossing].egress_ts_us
    if crossing < 50:
        raise ValueError("fewer than 50 prior departures")
    result = defaultdict(float)
    for state in STATES:
        for field in ("points", "samples", "error"):
            result[f"{state}_{field}"] = 0
    for segment in SEGMENTS:
        result[segment] = result[f"{segment}_samples"] = 0
    result["tail_points"] = result["tail_error"] = 0
    for i in range(crossing - 1, -1, -1):
        point = run.points[i]
        age = (now - point.egress_ts_us) & CLOCK_MASK
        if age > 50_000:
            break
        segment = "first25" if age > 25_000 else "next15" if age > 10_000 else "last10"
        state = STATES[run.states[i]]
        sample = point.sample is not None
        result["points"] += 1
        result["samples"] += sample
        result[f"{state}_points"] += 1
        result[f"{state}_samples"] += sample
        result[f"{state}_error"] += errors[i]
        result[segment] += errors[i]
        result[f"{segment}_samples"] += sample
        if i < start:
            result["tail_points"] += 1
            result["tail_error"] += errors[i]
    n = int(result["points"])
    for key in result:
        if key in SEGMENTS or key.endswith("_error"):
            result[key] /= n
    result["mae50"] = sum(result[k] for k in SEGMENTS)
    result["mae50pkt"] = fmean(errors[crossing - 50 : crossing])
    return dict(result)


def breakdown(run, trains, queue, original_bytes):
    """Charge the shared shim to the upstream record, and each packet to its own episode."""
    marked = list(reconstruction_errors(run.points, queue))
    errors = [e for _, _, e in marked]
    events = defaultdict(list)
    costs = defaultdict(lambda: dict.fromkeys(BUCKETS, 0))
    first = link_bytes(True, False)
    for train in trains:
        kind = train["kind"]
        lo = int(train["first_seq"]) - 1
        hi = lo + int(train["count"])
        before = set()
        crossed = False
        for j in range(lo, hi):
            if marked[j][1]:
                crossed = True
                result = event_metrics(run, errors, lo, j)
                for level, tag in ((1, "elevated"), (2, "burst")):
                    spell = timing(run, j, level, queue)
                    result[f"{tag}_early"] = int(spell.lead_us is not None and spell.lead_us > 0)
                    result[f"{tag}_record"] = int(
                        spell.sample_seq is not None and spell.sample_seq <= j
                    )
                events[kind].append(result)
                before.update(range(max(lo, j - int(result["points"])), j))
        cost = costs[kind]
        for j in range(lo, hi):
            extra = run.extra_bytes[j]
            upstream = first if extra >= first else 0
            cost["upstream"] += upstream
            bucket = "before" if j in before else "other" if crossed else "miss"
            cost[bucket] += extra - upstream
    # Slots have equal packet counts and sizes across all batch limits.
    scale = 100 * len(costs) / original_bytes
    return {
        kind: {
            **average(events[kind]),
            **{k: scale * v for k, v in cost.items()},
            "cost": scale * sum(cost.values()),
        }
        for kind, cost in costs.items()
    }


def score_trace(folder, cfg, rate, plans):
    trace = load_trace(folder)
    with (folder / "trains.csv").open(newline="") as stream:
        trains = list(csv.DictReader(stream))

    def score(run):
        return breakdown(run, trains, cfg["queue"], trace.original_bytes)

    cache = {}
    for (name, family), weights in plans.items():
        if family not in FAMILIES:
            continue
        for policy in weights:
            if policy not in cache:
                cache[policy] = score(replay(trace, policy, sampler_config(cfg, rate, policy)))
        for kind in KINDS:
            metrics = {p: cache[p][kind] for p in weights}
            yield name, family, kind, expectation(metrics, weights)

    predictive, depth = (plans["single-calibrated", f] for f in FAMILIES)
    (a,), (b,) = predictive, depth
    for recipient, donor in ((a, b), (b, a)):
        for swap in SWAPS:
            ports = [swapped_sampler(cfg, rate, (sw, 2), recipient, donor, swap) for sw in (1, 2)]
            for kind, metrics in score(replay_samplers(trace, *ports)).items():
                yield swap, recipient.name, kind, metrics


def collect(source, cfg, rate, plans):
    data = {}
    for seed in SEEDS:
        for mode, family, kind, values in score_trace(
            source / str(rate) / f"test-{seed}", cfg, rate, plans
        ):
            data[seed, mode, family, kind] = values
    return data


def summarize(data):
    """Pool rates and batch limits within a seed before any paired comparison."""
    for rate in (*RATES, "all"):
        rates = RATES if rate == "all" else (rate,)
        for kind in (*KINDS, "mean"):
            kinds = KINDS if kind == "mean" else (kind,)
            groups = defaultdict(list)
            for r in rates:
                for (seed, mode, family, k), metrics in data[r].items():
                    if k in kinds:
                        groups[mode, family, seed].append(metrics)
            for (mode, family, seed), values in groups.items():
                yield dict(
                    service_pps=rate,
                    kind=kind,
                    plan=mode,
                    family=family,
                    seed=seed,
                    **average(values),
                )


def contrasts(grouped):
    """Use the same test seeds for both sides, including changes within one trigger."""
    for rate in (*RATES, "all"):
        for kind in (*KINDS, "mean"):
            comparisons = [
                (mode, "ratelevel", mode, "gated") for mode in ("calibrated", "single-calibrated")
            ]
            if kind == "mean":
                comparisons.extend(
                    (swap, f, "single-calibrated", f) for f in FAMILIES for swap in SWAPS
                )
            for plan, first, reference, second in comparisons:
                a = grouped[rate, kind, plan, first]
                b = grouped[rate, kind, reference, second]
                for field in (
                    "mae50",
                    "mae50pkt",
                    "cost",
                    *BUCKETS,
                    *SEGMENTS,
                    "tail_error",
                    "samples",
                ):
                    changes = [a[s][field] - b[s][field] for s in SEEDS]
                    _, delta, lo, hi = bootstrap_interval(changes)
                    yield {
                        "service_pps": rate,
                        "kind": kind,
                        "plan": plan,
                        "first": first,
                        "reference": reference,
                        "second": second,
                        "metric": field,
                        "difference": delta,
                        "lo95": lo,
                        "hi95": hi,
                    }


def analyze(source, root):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    plans = load_plans(source, cfg)
    with ProcessPoolExecutor(len(RATES)) as pool:
        jobs = {r: pool.submit(collect, source, cfg, r, plans[r]) for r in RATES}
        rows = list(summarize({r: j.result() for r, j in jobs.items()}))
    write_csv(root / "seeds.csv", rows)
    grouped = defaultdict(dict)
    keys = ("service_pps", "kind", "plan", "family")
    for row in rows:
        group = grouped[tuple(row[k] for k in keys)]
        group[row["seed"]] = {k: v for k, v in row.items() if k not in keys and k != "seed"}
    write_csv(
        root / "means.csv",
        (
            dict(zip(keys, key, strict=True)) | average(list(values.values()))
            for key, values in grouped.items()
        ),
    )
    write_csv(root / "differences.csv", contrasts(grouped))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="completed UDP batch experiment")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="diagnosis-", dir=ROOT / "build"))
    print(root, flush=True)
    analyze(args.source, root)
