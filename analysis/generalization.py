"""Measure how frozen sampling plans transfer across matched queue trajectories."""

import argparse
import random
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import chain
from pathlib import Path
from statistics import fmean, median

import yaml

from analysis.budgets import sampler_config, score_run
from analysis.compare import write_csv
from analysis.floor import FAMILIES, load_plans
from analysis.floor_results import segments
from analysis.reconstruction import read_t1
from analysis.replay import online_policy
from analysis.shapes import expectation
from experiments.confirm import WINDOWS
from experiments.generalization import HOLD, PATTERNS, REFERENCE, SEEDS
from experiments.transfer import RATES

FLOOR_PAIRS = tuple((family, "floor") for family in FAMILIES if family != "floor")


def observed(run, trains):
    points = [p for p in read_t1(run) if p.switch_id == 2]
    for train in trains:
        lo = int(train["first_seq"]) - 1
        depth = PATTERNS[train["kind"]]
        # At a dequeue, the departed packet and remaining queue give the arrival count.
        plateau = [
            p.qdepth
            for p in points[lo : lo + int(train["count"])]
            if depth and 2 * depth <= p.port_seq - lo + p.qdepth < 2 * depth + HOLD
        ]
        yield {k: train[k] for k in ("seed", "kind", "slot", "target", "peak")} | {
            "hold_points": len(plateau),
            "median_hold_depth": median(plateau) if plateau else None,
        }


def pattern_metrics(events, trains, original_bytes, threshold):
    """Average over crossings. Charge all packets, including noncrossing episodes."""
    windows = defaultdict(list)
    by_seq = defaultdict(list)
    for event in events:
        windows[event["window_ms"]].append(event)
        by_seq[event["seq"]].append(event)
    if not by_seq or any(e["points"] != e["covered_points"] for e in events):
        raise ValueError("incomplete pattern coverage")
    parts = [segments(rows) for rows in by_seq.values()]
    return {
        **{f"mae{ms}": fmean(e["mae_packets"] for e in windows[ms]) for ms in WINDOWS},
        "cost": 100 * sum(t["extra_bytes"] for t in trains) / original_bytes,
        "miss_bytes": sum(t["extra_bytes"] for t in trains if t["peak"] < threshold),
        "samples": fmean(e["samples"] for e in windows[50]),
        "burst_samples": fmean(e["burst_samples"] for e in windows[50]),
        **{k: fmean(s[k] for s in parts) for k in parts[0]},
    }


def collect(
    root, rate, cfg, plans, seeds=SEEDS, kinds=tuple(PATTERNS), source=None, *, deployment=None
):
    relative = Path(str(rate))
    if deployment is not None:
        relative /= deployment
    folder = (source or root) / relative
    deployed = yaml.safe_load((folder / "config.yaml").read_text())
    online = online_policy(deployed)
    cap = plans.get(("cap-1.0", "floor"))
    if (cap is not None and cap != {online: 1.0}) or deployed != sampler_config(cfg, rate, online):
        raise ValueError(f"{rate}: unexpected online sampler")
    policies = sorted(set(chain.from_iterable(plans.values())) | {online})
    scores = []
    logs = defaultdict(list)
    for seed in seeds:
        run = folder / f"test-{seed}"
        details = defaultdict(list)
        results = list(
            score_run(run, cfg, rate, seed, policies, WINDOWS, deployed=deployed, details=details)
        )
        index = defaultdict(list)
        for name, rows in details.items():
            logs[name].extend(rows)
            for row in rows:
                index[name, row["policy"], row["kind"]].append(row)
        deployed_trains = [t for t in details["trains"] if t["policy"] == online.label]
        if kinds == tuple(PATTERNS):
            logs["observed"].extend(observed(run, deployed_trains))
        else:
            logs["observed"].extend(
                {k: t[k] for k in ("seed", "kind", "slot", "target", "peak")}
                for t in deployed_trains
            )
        counts = {
            sum(int(t["count"]) for t in deployed_trains if t["kind"] == kind) for kind in kinds
        }
        if len(counts) != 1:
            raise ValueError(f"{run}: unmatched packet counts")
        for kind in kinds:
            metrics = {
                p: pattern_metrics(
                    index["events", p.label, kind],
                    index["trains", p.label, kind],
                    results[0].original_bytes / len(kinds),
                    cfg["queue"]["event_threshold_packets"],
                )
                for p in policies
            }
            events = sum(e["window_ms"] == 50 for e in index["events", online.label, kind])
            for (plan, family), weights in plans.items():
                scores.append(
                    dict(
                        service_pps=rate,
                        plan=plan,
                        family=family,
                        kind=kind,
                        seed=seed,
                        events=events,
                        **expectation(metrics, weights),
                    )
                )
    for name, rows in logs.items():
        write_csv(root / relative / f"{name}.csv", rows)
    return scores


def average(rows):
    return {
        k: fmean(r[k] for r in rows)
        for k in rows[0]
        if k not in ("service_pps", "seed", "kind", "family", "plan", "events")
    }


def pooled(rows):
    indexed = defaultdict(list)
    for r in rows:
        indexed[r["plan"], r["family"], r["kind"], r["seed"]].append(r)
    for (plan, family, kind, seed), group in indexed.items():
        yield dict(
            service_pps="all",
            plan=plan,
            family=family,
            kind=kind,
            seed=seed,
            events=sum(r["events"] for r in group),
            **average(group),
        )


def estimates(group, draws, field="mae50"):
    """Use the same seed indices for every pattern and reselect the maximum on each draw."""
    samples = {}
    for kind in group:
        values = [r[field] for r in group[kind]]
        samples[kind] = [fmean(values)] + [fmean(values[i] for i in ids) for ids in draws]
    columns = list(samples.values())
    samples["mean"] = [fmean(col) for col in zip(*columns)]
    samples["worst"] = [max(col) for col in zip(*columns)]
    return samples


def paired_interval(delta):
    """Summarize the observed gap followed by 5,000 paired bootstrap gaps."""
    draws = sorted(delta[1:])
    return {"difference": delta[0], "lo95": draws[125], "hi95": draws[-126]}


def difference(first, second):
    return paired_interval([a - b for a, b in zip(first, second, strict=True)])


def summarize(rows, *, seeds=SEEDS, pairs=FLOOR_PAIRS, kinds=tuple(PATTERNS), reference=REFERENCE):
    rng = random.Random(2027)
    draws = [rng.choices(range(len(seeds)), k=len(seeds)) for _ in range(5000)]
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for row in rows:
        groups[row["service_pps"], row["plan"]][row["family"]][row["kind"]].append(row)
    tables = defaultdict(list)
    for (rate, plan), families in groups.items():
        samples, costs = {}, {}
        for family in families:
            patterns = families[family]
            keys = {"service_pps": rate, "plan": plan, "family": family}
            means = []
            for kind in kinds:
                group = patterns[kind]
                group.sort(key=lambda r: r["seed"])
                if tuple(r["seed"] for r in group) != seeds:
                    raise ValueError(f"incomplete pairing for {keys} {kind}")
                means.append(
                    dict(
                        **keys, kind=kind, events=sum(r["events"] for r in group), **average(group)
                    )
                )
            tables["means"].extend(means)
            worst = max(means, key=lambda r: r["mae50"])
            tables["summary"].append(
                dict(
                    **keys,
                    **average(means),
                    worst=worst["mae50"],
                    worst_kind=worst["kind"],
                    worst_cost=worst["cost"],
                )
            )
            sim = samples[family] = estimates(patterns, draws)
            costs[family] = estimates(patterns, draws, "cost")
            for kind in kinds:
                if reference is not None and kind != reference:
                    tables["shifts"].append(
                        dict(
                            **keys,
                            kind=kind,
                            reference=reference,
                            **difference(sim[kind], sim[reference]),
                        )
                    )
        for first, second in pairs:
            for kind, ref in samples[second].items():
                keys = {
                    "service_pps": rate,
                    "plan": plan,
                    "first": first,
                    "second": second,
                    "kind": kind,
                }
                tables["differences"].append(dict(**keys, **difference(samples[first][kind], ref)))
                if kind != "worst":
                    gap = difference(costs[first][kind], costs[second][kind])
                    tables["cost_gaps"].append(dict(**keys, **gap))
    return tables


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    evaluate_plans(root, cfg, plans, SEEDS, FLOOR_PAIRS)


def score_plans(root, cfg, plans, seeds, kinds, source=None):
    """Replay each distinct policy once per trace, including shared plan endpoints."""
    with ProcessPoolExecutor(len(RATES)) as pool:
        jobs = [
            pool.submit(collect, root, rate, cfg, plans[rate], seeds, kinds, source)
            for rate in RATES
        ]
        rows = [r for job in jobs for r in job.result()]
    rows += list(pooled(rows))
    return rows


def write_tables(root, rows, seeds, pairs, kinds, reference=None):
    write_csv(root / "seeds.csv", rows)
    for name, records in summarize(
        rows, seeds=seeds, pairs=pairs, kinds=kinds, reference=reference
    ).items():
        write_csv(root / f"{name}.csv", records)


def evaluate_plans(
    root, cfg, plans, seeds, pairs, *, kinds=tuple(PATTERNS), reference=REFERENCE, source=None
):
    rows = score_plans(root, cfg, plans, seeds, kinds, source)
    write_tables(root, rows, seeds, pairs, kinds, reference)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
