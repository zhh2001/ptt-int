"""Measure the transfer of cost-matched whole-run mixtures to controlled queue shapes."""

import argparse
import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import chain
from math import isclose
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import TEST_SEEDS, candidates, sampler_config, score_run
from analysis.compare import bootstrap_interval, write_csv
from analysis.frontier import FAMILIES, calibrate
from analysis.rate_control import CONFIRM_SEEDS, grid
from analysis.reconstruction import read_t1
from analysis.recovery import seed_means
from analysis.replay import load_trace, online_policy, replay
from experiments.confirm import WINDOWS
from experiments.shapes import CALIBRATION, CHANGES, SEEDS, SLOPES, phases
from experiments.transfer import MIXES, RATES


def load_plans(root, cfg):
    labels = {p.label: p for p in chain(candidates(cfg), grid(cfg))}
    plans = defaultdict(lambda: defaultdict(dict))
    with (root / "plans.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            rate, cap = int(r["service_pps"]), float(r["budget_pct"])
            policy = labels[r["policy"]]
            plans[rate][r["mode"], cap, policy.name][policy] = float(r["probability"])
    return {rate: dict(rows) for rate, rows in plans.items()}


def add_calibration(root, cfg, plans):
    records = []
    for rate in RATES:
        folder = root / str(rate)
        deployed = yaml.safe_load((folder / "config.yaml").read_text())
        policies = {
            p for (mode, _, _), pair in plans[rate].items() if mode == "matched" for p in pair
        }
        costs = defaultdict(list)
        for seed in CALIBRATION:
            trace = load_trace(folder / f"calibrate-{seed}")
            replay(trace, online_policy(deployed), deployed, verify=True)
            for p in sorted(policies):
                run = replay(trace, p, sampler_config(cfg, rate, p))
                costs[p].append(100 * sum(run.extra_bytes) / trace.original_bytes)
        means = {p: fmean(values) for p, values in costs.items()}
        target, selected = calibrate(means)
        for family, pair in selected.items():
            plans[rate]["calibrated", None, family] = pair
        for p, cost in means.items():
            records.append(
                {
                    "service_pps": rate,
                    "policy": p.label,
                    "calibration_cost_pct": cost,
                    "target_pct": target,
                    "probability": selected[p.name].get(p, 0),
                }
            )
    write_csv(root / "calibration.csv", records)


def expectation(metrics, probabilities):
    """Average full-run outcomes, preserving the deployed state within each run."""
    if not isclose(sum(probabilities.values()), 1) or min(probabilities.values()) < 0:
        raise ValueError("invalid policy probabilities")
    return {
        field: sum(weight * metrics[p][field] for p, weight in probabilities.items())
        for field in metrics[next(iter(probabilities))]
    }


def pairs(plans, metrics, **keys):
    for mode, cap, family in plans:
        if family != FAMILIES[0]:
            continue
        a, b = [expectation(metrics, plans[mode, cap, name]) for name in FAMILIES]
        yield dict(
            keys,
            mode=mode,
            budget_pct=cap,
            **{f"ptt_{k}": v for k, v in a.items()},
            **{f"depth_{k}": v for k, v in b.items()},
            diff_mae=b["mae"] - a["mae"],
            diff_cost_pct=b["cost_pct"] - a["cost_pct"],
        )


def characterize(directory, seed, threshold):
    """Use cumulative dequeues plus backlog to locate the offered phase boundaries."""
    points = [p for p in read_t1(directory) if p.switch_id == 2]
    with (directory / "trains.csv").open(newline="") as stream:
        for train in csv.DictReader(stream):
            lo = int(train["first_seq"]) - 1
            episode = points[lo : lo + int(train["count"])]
            slope, turns = float(train["slope"]), int(train["turns"])
            stages = list(phases(slope, turns, int(train["target"])))
            start = sum(stages[0])
            end = sum(d + q for d, q in stages[:-1])
            middle = [p.qdepth for p in episode if start <= p.port_seq + p.qdepth - lo < end]
            final = next(p for p in episode if p.port_seq + p.qdepth - lo >= end)
            crossing = next((p for p in episode if p.qdepth >= threshold), None)
            rise = None
            if crossing and crossing.port_seq > final.port_seq:
                rise = (crossing.qdepth - final.qdepth) / (crossing.port_seq - final.port_seq)
            yield dict(
                seed=seed,
                **train,
                middle_min=min(middle),
                middle_max=max(middle),
                final_start=final.qdepth,
                observed_slope=rise,
                crossed=int(crossing is not None),
            )


def by_shape(plans, results, log, rate, seed, threshold):
    """Assign overhead to all trains and error only to observed crossings."""
    events, trains = defaultdict(list), defaultdict(list)
    for r in log["events"]:
        events[r["kind"], r["policy"], r["window_ms"]].append(r)
    for r in log["trains"]:
        trains[r["kind"], r["policy"]].append(r)
    packet_count = sum(
        int(t["count"]) for t in log["trains"] if t["policy"] == results[0].policy.label
    )
    per_packet = results[0].original_bytes / packet_count
    shapes = {t["kind"]: (float(t["slope"]), int(t["turns"])) for t in log["trains"]}
    for kind, (slope, turns) in sorted(shapes.items()):
        for ms in WINDOWS:
            metrics = {}
            for r in results:
                if r.window_ms != ms:
                    continue
                rows = events[kind, r.policy.label, ms]
                episodes = trains[kind, r.policy.label]
                if not rows:
                    raise ValueError(f"no crossings for {rate}, {seed}, {kind}")
                cost = 100 * sum(t["extra_bytes"] for t in episodes)
                original = per_packet * sum(int(t["count"]) for t in episodes)
                metrics[r.policy] = {
                    "mae": fmean(e["mae_packets"] for e in rows),
                    "cost_pct": cost / original,
                    "samples": fmean(e["samples"] for e in rows),
                    "burst_samples": fmean(e["burst_samples"] for e in rows),
                    "early_burst": fmean((e["burst_sample_lead_us"] or 0) > 0 for e in rows),
                    "miss_bytes": sum(t["extra_bytes"] for t in episodes if t["peak"] < threshold),
                }
            yield from pairs(
                plans,
                metrics,
                seed=seed,
                service_pps=rate,
                window_ms=ms,
                slope=slope,
                turns=turns,
                events=len(rows),
            )


def score_rate(source, output, rate, seeds, plans, controlled):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    folder = source / str(rate)
    deployed = yaml.safe_load((folder / "config.yaml").read_text())
    (online,) = plans["shared", 1.0, "gated"]
    if deployed != sampler_config(cfg, rate, online):
        raise ValueError("unexpected online sampler")
    policies = sorted(set(chain.from_iterable(plans.values())))
    runs, cells, endpoints = [], [], []
    details = defaultdict(list)
    for seed in seeds:
        log = defaultdict(list) if controlled else None
        results = []
        for mix in ("",) if controlled else MIXES:
            results.extend(
                score_run(
                    folder / mix / f"test-{seed}",
                    cfg,
                    rate,
                    seed,
                    policies,
                    WINDOWS,
                    deployed=deployed,
                    details=log,
                )
            )
        if controlled:
            threshold = cfg["queue"]["event_threshold_packets"]
            details["observed"].extend(characterize(folder / f"test-{seed}", seed, threshold))
            cells.extend(by_shape(plans, results, log, rate, seed, threshold))
            for name, rows in log.items():
                details[name].extend(rows)
        else:
            results = list(seed_means(results))
        endpoints.extend(dict(r._asdict(), policy=r.policy.label) for r in results)
        for ms in WINDOWS:
            metrics = {}
            for r in results:
                if r.window_ms == ms:
                    metrics[r.policy] = {"mae": r.mae, "cost_pct": r.cost}
                    if controlled:
                        metrics[r.policy].update(
                            all_mae=r.all_mae,
                            falling_mae=r.falling_mae,
                            miss_bytes=r.noncrossing_bytes,
                        )
            runs.extend(
                pairs(
                    plans,
                    metrics,
                    seed=seed,
                    service_pps=rate,
                    window_ms=ms,
                    events=results[0].events,
                )
            )
    directory = output / str(rate)
    directory.mkdir(exist_ok=True, parents=True)
    write_csv(directory / "endpoints.csv", endpoints)
    for name, rows in details.items():
        write_csv(directory / f"{name}.csv", rows)
    return runs, cells


def pool_rates(rows):
    """Keep the three rates with the same seed together for the bootstrap."""
    keys = ["seed", "mode", "budget_pct", "window_ms"]
    if "slope" in rows[0]:
        keys.extend(("slope", "turns"))
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in keys)].append(r)
    for key, group in groups.items():
        if sorted(r["service_pps"] for r in group) != list(RATES):
            raise ValueError(f"incomplete rate block {key}")
        row = dict(
            zip(keys, key, strict=True), service_pps="all", events=sum(r["events"] for r in group)
        )
        row.update({k: fmean(r[k] for r in group) for k in group[0] if k not in row})
        yield row


def summarize(rows):
    keys = ["mode", "budget_pct", "window_ms", "service_pps"]
    if "slope" in rows[0]:
        keys.extend(("slope", "turns"))
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in keys)].append(r)
    for key, group in groups.items():
        row = dict(
            zip(keys, key, strict=True), seeds=len(group), events=sum(r["events"] for r in group)
        )
        for field in group[0]:
            if field == "seed" or field in row:
                continue
            values = [r[field] for r in group]
            row[field] = fmean(values)
            if field in ("diff_mae", "diff_cost_pct"):
                _, _, lo, hi = bootstrap_interval(values)
                row[field + "_lo95"], row[field + "_hi95"] = lo, hi
        yield row


def contrasts(cells):
    """Within-seed changes in the depth-minus-predictor gap, averaging over the other factor."""
    groups = defaultdict(dict)
    for r in cells:
        if r["window_ms"] == 50 and (r["budget_pct"] == 1 or r["mode"] == "calibrated"):
            groups[r["mode"], r["service_pps"], r["seed"]][r["slope"], r["turns"]] = r
    results = defaultdict(list)
    for (mode, rate, _), block in groups.items():
        for label, pairs_ in (
            ("fast_minus_slow", [((2, t), (0.5, t)) for t in CHANGES]),
            ("one_minus_flat", [((s, 1), (s, 0)) for s in SLOPES]),
            ("three_minus_one", [((s, 3), (s, 1)) for s in SLOPES]),
        ):
            for field in ("diff_mae", "diff_cost_pct"):
                delta = fmean(block[a][field] - block[b][field] for a, b in pairs_)
                results[mode, rate, label, field].append(delta)
    for (mode, rate, label, field), values in results.items():
        n, diff, lo, hi = bootstrap_interval(values)
        yield {
            "mode": mode,
            "service_pps": rate,
            "contrast": label,
            "metric": field,
            "seeds": n,
            "change": diff,
            "lo95": lo,
            "hi95": hi,
        }


def analyze(source, output, seeds, plans, *, controlled=False):
    runs, cells = [], []
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = [
            pool.submit(score_rate, source, output, rate, seeds, plans[rate], controlled)
            for rate in RATES
        ]
        for job in jobs:
            scores, shapes = job.result()
            runs.extend(scores)
            cells.extend(shapes)
    for name, rows in (("comparison", runs), ("cells", cells)):
        if rows:
            rows.extend(list(pool_rates(rows)))
            write_csv(output / f"{name}-seeds.csv", rows)
            write_csv(output / f"{name}.csv", summarize(rows))
    if cells:
        write_csv(output / "contrasts.csv", contrasts(cells))
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--previous", type=Path, nargs=2, metavar=("BUDGETS", "CONTROLS"))
    args = parser.parse_args()
    root = args.root
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    if args.previous:
        analyze(args.previous[0], root / "budgets", TEST_SEEDS, plans)
        analyze(args.previous[1], root / "controls", CONFIRM_SEEDS, plans)
    add_calibration(root, cfg, plans)
    analyze(root, root / "shapes", SEEDS, plans, controlled=True)


if __name__ == "__main__":
    main()
