"""Compare single-history and window-specific samplers on MAWI arrival traces."""

import argparse
import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.applicability import frozen_runs
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import frontier
from analysis.immediate import SHARES, variants
from analysis.joint import plan_rows, query_points
from analysis.mawi import capture_path
from analysis.mawi_strata import date_gaps, strata, summarize
from analysis.reconstruction import measure_events
from analysis.shapes import expectation
from analysis.window_tuning import CAP, objectives
from experiments.immediate import FAMILIES, SEEDS
from experiments.mawi import SIZE, TEST, tuning_scores
from experiments.transfer import RATES

KEYS = ("source", "study", "metric")
DECOMPOSITION = ("joint", "separate", "extra")
LOCAL = ("single", "tiesingle", "matched", "cap")


def grid(cfg):
    return (policy for policy in variants(cfg) if policy.name in FAMILIES)


def common_target(scores, rate):
    """Match all three objectives, allowing interpolation on zero-error plateaus."""
    target = CAP
    for family in FAMILIES:
        windows = {ms: scores[rate, ms, family] for ms in (50, 10)}
        for share in SHARES:
            points = query_points(windows, share)
            end = frontier(points)[-1]
            limit = max(p.cost for p in points if p.mae == 0) if end.mae == 0 else end.cost
            target = min(target, limit)
    return target


def short_ties(scores, rate, family):
    """Use long-window error only among exact short-window minima under the cap."""
    long = {p.label: p.mae for p in scores[rate, 50, family]}
    eligible = [p for p in scores[rate, 10, family] if p.cost <= CAP]
    best = min(p.mae for p in eligible)
    tied = [p for p in eligible if p.mae == best]
    winner = min(tied, key=lambda p: (long[p.label], p.cost, p.label))
    return {
        "service_pps": rate,
        "family": family,
        "ties": len(tied),
        "policy": winner.label,
        "tune_cost": winner.cost,
        "mae10": best,
        "mae50": long[winner.label],
    }


def selections(scores):
    for rate in RATES:
        target = common_target(scores, rate)
        for family in FAMILIES:
            alt = short_ties(scores, rate, family)
            for row in plan_rows(scores, rate, family, target, SHARES):
                yield row
                if row["plan"] == "single-100":
                    yield dict(
                        row,
                        plan="tiesingle-100",
                        policy=alt["policy"],
                        tune_cost=alt["tune_cost"],
                    )


def frozen_settings(root, synthetic, cfg):
    """Keep each source's joint and specialist choices together at the same rate."""
    settings = {rate: {} for rate in RATES}
    for name in ("mawi", *SEEDS):
        folder = root if name == "mawi" else synthetic / name
        plans = load_plans(folder, cfg, grid_factory=grid)
        for rate in RATES:
            for mode in LOCAL if name == "mawi" else ("single",):
                for family in FAMILIES:
                    for share in SHARES:
                        plan = "single" if mode == "tiesingle" and share != 100 else mode
                        weights = plans[rate][f"{plan}-{share}", family]
                        if mode.endswith("single") and list(weights.values()) != [1.0]:
                            raise ValueError(f"expected one setting in {folder} for {family}")
                        settings[rate][name, mode, family, share] = weights
    return settings


def event_scores(runs, queue):
    """Keep pre-window history and pair the two losses by crossing sequence."""
    scores = defaultdict(lambda: defaultdict(dict))
    for policy, run in runs.items():
        for point, ms, result in measure_events(
            run.points, queue, (50, 10), include_same_us=True
        ):
            if result.coverage != 1:
                raise ValueError(f"incomplete {ms} ms window before {point.port_seq}")
            scores[point.port_seq][policy][ms] = result.mae_packets
    return scores


def decompose(scores, plans):
    """Mix losses after reconstruction, using the same joint policy for both queries."""
    joint = expectation(scores, plans[50])
    long = expectation(scores, plans[0])[50]
    short = expectation(scores, plans[100])[10]
    loss = (joint[50] + joint[10]) / 2
    separate = (long + short) / 2
    return {
        "mae50": joint[50],
        "mae10": joint[10],
        "specialist50": long,
        "specialist10": short,
        "joint": loss,
        "separate": separate,
        "extra": loss - separate,
    }


def score_date(source, cfg, settings, rate, date):
    path = capture_path(source / "mawi", rate, date)
    trace, _, runs = frozen_runs(path, cfg, rate, settings)
    with (path / "trains.csv").open(newline="") as stream:
        dilation = [float(r["dilation"]) for r in csv.DictReader(stream)]
    scores = event_scores(runs, cfg["queue"])
    if not scores:
        raise ValueError(f"no crossing in {path}")
    costs = {
        p: {"cost": 100 * sum(r.extra_bytes) / trace.original_bytes} for p, r in runs.items()
    }
    events, rows = [], []
    for name, mode, family, share in settings:
        if share != 50:
            continue
        plans = {s: settings[name, mode, family, s] for s in SHARES}
        meta = {
            "source": name,
            "study": mode,
            "family": family,
            "date": date,
            "service_pps": rate,
        }
        errors = {seq: decompose(values, plans) for seq, values in scores.items()}
        if name == "mawi" and mode == "single":
            for seq, values in errors.items():
                segment = (seq - 1) // SIZE
                events.append(
                    dict(
                        **meta,
                        window_ms="joint",
                        seq=seq,
                        segment=segment + 1,
                        dilation=dilation[segment],
                        **values,
                    )
                )
        metrics = {k: fmean(e[k] for e in errors.values()) for k in next(iter(errors.values()))}
        for s, key in ((50, "cost"), (0, "specialist_cost50"), (100, "specialist_cost10")):
            metrics[key] = expectation(costs, plans[s])["cost"]
        for metric, value in metrics.items():
            rows.append(dict(**meta, events=len(scores), metric=metric, value=value))
    return rows, events


def evaluate(source, synthetic, root, workers):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    scores = objectives(root)
    write_csv(root / "plans.csv", selections(scores))
    write_csv(
        root / "ties.csv",
        (short_ties(scores, rate, family) for rate in RATES for family in FAMILIES),
    )
    settings = frozen_settings(root, synthetic, cfg)
    with ProcessPoolExecutor(workers) as pool:
        jobs = [
            pool.submit(score_date, source, cfg, settings[rate], rate, date)
            for date in TEST
            for rate in RATES
        ]
        rows, events = [], []
        for job in jobs:
            data, details = job.result()
            rows.extend(data)
            events.extend(details)
    daily = list(date_gaps(rows, families=FAMILIES, keys=KEYS, counts=("events",)))
    write_csv(root / "daily.csv", daily)
    write_csv(
        root / "summary.csv",
        summarize(daily, keys=(*KEYS, "service_pps"), counts=("events",), families=FAMILIES),
    )
    write_csv(root / "events.csv", events)
    split = list(date_gaps(strata(events, metrics=DECOMPOSITION), families=FAMILIES))
    write_csv(root / "strata_daily.csv", split)
    write_csv(root / "strata.csv", summarize(split, families=FAMILIES))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mawi", type=Path, help="original MAWI capture directory")
    parser.add_argument("synthetic", type=Path, help="paired deployment directory with runs/")
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    write_csv(args.output / "tuning.csv", tuning_scores(args.mawi, args.workers, grid))
    evaluate(args.mawi, args.synthetic / "runs", args.output, args.workers)


if __name__ == "__main__":
    main()
