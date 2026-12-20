"""Decompose pre-crossing errors by queue variation, reversals and window coverage."""

import argparse
import tempfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from analysis.applicability import (
    MODES,
    extract,
    frozen_runs,
    intervals,
    split_window,
    summarize,
)
from analysis.compare import write_csv
from analysis.diagnosis import FAMILIES, SEGMENTS
from analysis.gap_model import EVENT, group
from analysis.reconstruction import CLOCK_MASK, event_windows
from analysis.shapes import expectation
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

WINDOWS = ("50ms", "50deq")


class Residual(NamedTuple):
    signed: int
    variation: int
    canceled: int
    age: int


def residuals(points):
    """Accumulate positive and negative depth changes since the latest report."""
    last = None
    result = []
    for i, point in enumerate(points):
        if point.sample is not None:
            last = i
            up = down = 0
        elif last is None:
            raise ValueError("missing initial queue report")
        else:
            delta = point.qdepth - points[i - 1].qdepth
            up += max(delta, 0)
            down += max(-delta, 0)
        signed = point.qdepth - points[last].sample
        result.append(Residual(signed, up + down, 2 * min(up, down), i - last))
    return result


def account(history, indices, denominator):
    """Use the parent window's denominator even when scoring a single segment."""
    values = [history[i] for i in indices]
    variation = sum(x.variation for x in values)
    canceled = sum(x.canceled for x in values)
    under = sum(max(x.signed, 0) for x in values)
    over = sum(max(-x.signed, 0) for x in values)
    if variation - canceled != under + over:
        raise ValueError("variation does not reproduce absolute error")
    return {
        "variation": variation / denominator,
        "canceled": canceled / denominator,
        "under": under / denominator,
        "over": over / denominator,
        "mae": (under + over) / denominator,
        "age": sum(x.age for x in values) / denominator,
        "samples": sum(x.age == 0 for x in values),
    }


def tails(histograms, choices):
    """Mix signed empirical tails, preserving the integer errors of each replay."""
    mass = Counter()
    for policy, probability in choices.items():
        histogram = histograms[policy]
        total = histogram.total()
        for error, count in histogram.items():
            mass[error] += probability * count / total
    result = {}
    under = over = 0
    for k in range(max(map(abs, mass)), 0, -1):
        under += mass[k]
        over += mass[-k]
        result[k] = (under, over)
    return result


def scopes(crossing, window):
    """Partition the time window and independently take the last 50 departures."""
    stop = crossing.port_seq - 1
    if stop < 50 or not window:
        raise ValueError(
            "paired windows require 50 prior departures and a nonempty 50 ms"
        )
    yield from split_window(crossing, window).items()
    yield "50ms", range(stop - len(window), stop)
    yield "50deq", range(stop - 50, stop)


def trace_rows(directory, cfg, rate, plans, workload, seed):
    trace, kinds, runs = frozen_runs(directory, cfg, rate, plans)
    histories = {p: residuals(run.points) for p, run in runs.items()}
    costs = {
        p: {"cost": 100 * sum(r.extra_bytes) / trace.original_bytes}
        for p, r in runs.items()
    }
    for crossing, _, window in event_windows(
        trace.bottleneck, cfg["queue"], (50,), include_same_us=True
    ):
        for segment, indices in scopes(crossing, window):
            whole = segment in WINDOWS
            n = len(indices) if whole else len(window)
            metrics = {p: account(h, indices, n) for p, h in histories.items()}
            if whole:
                start = trace.bottleneck[indices[0]]
                histograms = {
                    p: Counter(h[i].signed for i in indices)
                    for p, h in histories.items()
                }
            for mode in MODES:
                row = dict(
                    mode=mode,
                    workload=workload,
                    service_pps=rate,
                    seed=seed,
                    kind=kinds[crossing.port_seq - 1],
                    seq=crossing.port_seq,
                    segment=segment,
                    points=len(indices),
                    window_points=n,
                )
                if whole:
                    row["start_depth"] = start.qdepth
                    row["start_ms"] = (
                        (crossing.egress_ts_us - start.egress_ts_us) & CLOCK_MASK
                    ) / 1000
                    row["tails"] = {}
                for family in FAMILIES:
                    choices = plans[mode, family]
                    values = expectation(metrics, choices)
                    if whole:
                        values.update(expectation(costs, choices))
                        row["tails"][family] = tails(histograms, choices)
                    row.update({family + "_" + k: v for k, v in values.items()})
                row["variation_gap"] = (
                    row["ratelevel_variation"] - row["gated_variation"]
                )
                row["cancellation_gain"] = (
                    row["gated_canceled"] - row["ratelevel_canceled"]
                )
                row["gap"] = row["ratelevel_mae"] - row["gated_mae"]
                yield row


def tail_events(windows):
    """Pool inclusive tails and their first differences at each integer error."""
    limit = max(max(t, default=0) for r in windows for t in r["tails"].values())
    for k in range(1, max(limit, 1) + 1):
        events = []
        for r in windows:
            row = {key: r[key] for key in (*EVENT, "mode", "segment")}
            for family, curve in r["tails"].items():
                under, over = curve.get(k, (0, 0))
                up_next, down_next = curve.get(k + 1, (0, 0))
                row[family + "_under"] = under
                row[family + "_over"] = over
                row[family] = under + over
                row[family + "_exact_under"] = under - up_next
                row[family + "_exact_over"] = over - down_next
                row[family + "_exact"] = (under - up_next) + (over - down_next)
            row["gap"] = row["ratelevel"] - row["gated"]
            row["exact_contribution"] = k * (
                row["ratelevel_exact"] - row["gated_exact"]
            )
            events.append(row)
        yield k, events


def window_shifts(windows):
    """Pair by crossing before resampling so that the two windows stay together."""
    for key, pair in group(windows, *EVENT, "mode").items():
        gaps = {r["segment"]: r["gap"] for r in pair}
        yield dict(
            zip((*EVENT, "mode"), key),
            segment="shift",
            gap=gaps["50deq"] - gaps["50ms"],
        )


def paired_intervals(rows):
    for rate in (*RATES, "all"):
        subset = [r for r in rows if rate == "all" or r["service_pps"] == rate]
        for result in intervals(subset):
            yield dict(service_pps=rate, **result)


def analyze(root, rows):
    windows = [r for r in rows if r["segment"] in WINDOWS]
    segments = [r for r in rows if r["segment"] in SEGMENTS]
    tails, bounds = [], []
    for k, events in tail_events(windows):
        tails.extend(dict(r, threshold=k) for r in summarize(events))
        exact = [dict(r, gap=r["exact_contribution"]) for r in events]
        bounds.extend(dict(r, threshold=k) for r in paired_intervals(exact))
    write_csv(root / "tails.csv", tails)
    write_csv(root / "tail_intervals.csv", bounds)
    windows = [{k: v for k, v in r.items() if k != "tails"} for r in windows]
    write_csv(root / "windows.csv", windows)
    write_csv(root / "segments.csv", segments)
    write_csv(root / "window_means.csv", summarize(windows))
    write_csv(root / "segment_means.csv", summarize(segments))
    write_csv(
        root / "intervals.csv", paired_intervals(rows + list(window_shifts(windows)))
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    parser.add_argument("--holds", type=Path, required=True)
    parser.add_argument("--retune", type=Path, required=True)
    parser.add_argument("--hybrid", type=Path, required=True)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="variation-", dir=ROOT / "build"))
    print(root, flush=True)
    sources = {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid}
    analyze(root, list(extract(args.baselines, sources, trace_rows)))


if __name__ == "__main__":
    main()
