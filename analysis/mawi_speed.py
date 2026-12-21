"""Pair speed variants of the same MAWI segments before comparing reporting errors."""

import argparse
import csv
from collections import defaultdict
from itertools import pairwise
from math import fsum
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES
from analysis.gap_model import group
from analysis.mawi import MODES, replay_date
from analysis.mawi_strata import METRICS, crossing_scores, summarize
from analysis.reconstruction import CLOCK_MASK, mark_crossings
from analysis.window_tuning import candidates
from experiments.mawi import SIZE, TEST
from experiments.mawi_speed import FACTORS
from experiments.transfer import RATES

SPEEDS = tuple(FACTORS)
KEYS = ("study", "window_ms", "metric", "speed", "service_pps")


def longest_gap(samples):
    """Return the largest departure gap inside a trial and the sequence after it."""
    return max(
        ((b.egress_ts_us - a.egress_ts_us) & CLOCK_MASK, b.port_seq)
        for a, b in pairwise(samples)
    )


def observations(trains, trace, cfg):
    """Identify first crossings from observed queue depth independently of reports."""
    events = defaultdict(list)
    for p, crossing in mark_crossings(trace.bottleneck, cfg["queue"]):
        if crossing:
            events[(p.port_seq - 1) // SIZE].append(p.port_seq)
    rows = []
    for index, trial in enumerate(trains):
        start = int(trial["first_seq"]) - 1
        end = start + SIZE
        down = trace.bottleneck[start:end]
        up = trace.upstream[start:end]
        up_gap, up_seq = longest_gap(up)
        down_gap, down_seq = longest_gap(down)
        idle = None
        if start:
            idle = (
                down[0].egress_ts_us - trace.bottleneck[start - 1].egress_ts_us
            ) & CLOCK_MASK
        rows.append(
            {
                "segment": int(trial["segment"]),
                "speed": trial["kind"],
                "position": int(trial["position"]),
                "interval_factor": float(trial["interval_factor"]),
                "first_seq": start + 1,
                "ideal_peak": float(trial["ideal_peak"]),
                "observed_peak": max(p.qdepth for p in down),
                "upstream_span_us": (up[-1].egress_ts_us - up[0].egress_ts_us) & CLOCK_MASK,
                "upstream_gap_us": up_gap,
                "upstream_gap_seq": up_seq,
                "bottleneck_gap_us": down_gap,
                "bottleneck_gap_seq": down_seq,
                "idle_us": idle,
                "initial_depth": down[0].qdepth,
                "crossings": len(events[index]),
                "first_crossing": events[index][0] if events[index] else None,
            }
        )
    for subset in group(rows, "segment").values():
        if sorted(r["speed"] for r in subset) != sorted(SPEEDS):
            raise ValueError("expected one trial of each speed per segment")
        paired = all(r["crossings"] for r in subset)
        for row in subset:
            row["paired"] = paired
    return rows


def costs(trials, runs, plans, original_bytes):
    """Charge both links for every packet, including trials with no crossing."""
    per_trial = original_bytes / len(trials)
    for trial in trials:
        start = trial["first_seq"] - 1
        extra = {p: sum(run.extra_bytes[start : start + SIZE]) for p, run in runs.items()}
        for mode in MODES:
            for family in FAMILIES:
                weights = plans[f"{mode}-50", family]
                cost = 100 * fsum(w * extra[p] for p, w in weights.items()) / per_trial
                yield {
                    "segment": trial["segment"],
                    "speed": trial["speed"],
                    "study": mode,
                    "family": family,
                    "paired": trial["paired"],
                    "cost_pct": cost,
                }


def score_run(folder, cfg, plans, date, rate):
    trace, _, active, _, runs = replay_date(folder, cfg, plans, rate, date)
    path = folder / str(rate) / active.name / f"test-{date}"
    with (path / "trains.csv").open(newline="") as stream:
        trials = observations(csv.DictReader(stream), trace, cfg)
    first = {t["first_crossing"]: t for t in trials if t["paired"]}
    scores = []
    for row in crossing_scores(runs, cfg["queue"], plans):
        if row["seq"] in first:
            t = first[row["seq"]]
            scores.append(dict(segment=t["segment"], speed=t["speed"], **row))
    return trials, scores, list(costs(trials, runs, plans, trace.original_bytes))


def cells(events, charges):
    """Compute all three means and the paired fast-minus-slow contrast in each cell."""
    for (date, rate, mode, ms), rows in group(
        events, "date", "service_pps", "study", "window_ms"
    ).items():
        for metric in METRICS:
            yield from compare(rows, date, rate, mode, ms, metric)
    for (date, rate, mode), rows in group(charges, "date", "service_pps", "study").items():
        yield from compare(rows, date, rate, mode, "run", "cost_pct")
        paired = [r for r in rows if r["paired"]]
        if paired:
            yield from compare(paired, date, rate, mode, "paired", "cost_pct")


def compare(rows, date, rate, mode, ms, metric):
    by_segment = group(rows, "segment")
    means = defaultdict(list)
    for data in by_segment.values():
        values = {(r["speed"], r["family"]): r[metric] for r in data}
        for family in FAMILIES:
            for speed in SPEEDS:
                means[speed, family].append(values[speed, family])
            means["fast-slow", family].append(values["fast", family] - values["slow", family])
    for speed in (*SPEEDS, "fast-slow"):
        p, d = [fmean(means[speed, f]) for f in FAMILIES]
        yield {
            "date": date,
            "service_pps": rate,
            "study": mode,
            "window_ms": ms,
            "metric": metric,
            "speed": speed,
            "segments": len(by_segment),
            "gated": p,
            "ratelevel": d,
            "difference": d - p,
        }


def daily(rows):
    """Weight service rates equally inside each date, keeping the three speeds together."""
    keys = ("date", *KEYS[:-1])
    for key, data in group(rows, *keys).items():
        yield from data
        if sorted(r["service_pps"] for r in data) == list(RATES):
            yield dict(
                zip(keys, key),
                service_pps="all",
                segments=sum(r["segments"] for r in data),
                **{k: fmean(r[k] for r in data) for k in (*FAMILIES, "difference")},
            )


def coverage(trials):
    for rate in (*RATES, "all"):
        for speed in SPEEDS:
            rows = [
                r
                for r in trials
                if r["speed"] == speed and (rate == "all" or r["service_pps"] == rate)
            ]
            crossed = sum(bool(r["crossings"]) for r in rows)
            yield {
                "service_pps": rate,
                "speed": speed,
                "trials": len(rows),
                "crossed": crossed,
                "crossing_pct": 100 * crossed / len(rows),
                "paired": sum(r["paired"] for r in rows),
                "mean_peak": fmean(r["observed_peak"] for r in rows),
                "max_peak": max(r["observed_peak"] for r in rows),
                "min_idle_us": min(r["idle_us"] for r in rows if r["idle_us"] is not None),
                "max_initial_depth": max(r["initial_depth"] for r in rows),
            }


def filter_triplets(trials, rows, threshold_us, *, check_internal=False):
    """Apply the same triplet exclusions to error scores and byte charges."""
    excluded = {
        (t["date"], t["service_pps"], t["segment"])
        for t in trials
        if (t["idle_us"] is not None and t["idle_us"] < threshold_us)
        or (
            check_internal and max(t["upstream_gap_us"], t["bottleneck_gap_us"]) >= threshold_us
        )
    }
    return [
        row for row in rows if (row["date"], row["service_pps"], row["segment"]) not in excluded
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed MAWI speed experiment")
    root = parser.parse_args().directory
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    folder = root / "mawi"
    plans = load_plans(folder, cfg, grid_factory=candidates)
    trials, events, charges = [], [], []
    for date in TEST:
        for rate in RATES:
            scored = score_run(folder, cfg, plans[rate], date, rate)
            for target, rows in zip((trials, events, charges), scored, strict=True):
                target.extend(dict(date=date, service_pps=rate, **r) for r in rows)
    for name, rows in (("trials", trials), ("events", events), ("costs", charges)):
        write_csv(root / f"{name}.csv", rows)
    write_csv(root / "coverage.csv", coverage(trials))
    rows = list(daily(cells(events, charges)))
    write_csv(root / "daily.csv", rows)
    write_csv(root / "summary.csv", summarize(rows, keys=KEYS, counts=("segments",)))
    for name, internal in (("idle", False), ("timing", True)):
        retained = [
            filter_triplets(trials, data, cfg["fsm"]["idle_reset_us"], check_internal=internal)
            for data in (events, charges)
        ]
        sensitivity = daily(cells(*retained))
        write_csv(
            root / f"{name}_summary.csv",
            summarize(sensitivity, keys=KEYS, counts=("segments",)),
        )


if __name__ == "__main__":
    main()
