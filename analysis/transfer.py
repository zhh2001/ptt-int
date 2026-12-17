"""Measure transfer of frozen T1 configurations across service rates and mixes."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from itertools import pairwise
from pathlib import Path
from statistics import median

import yaml

from analysis.compare import report, write_csv, write_results
from analysis.reconstruction import CLOCK_MASK, event_windows, read_t1
from analysis.recovery import FAMILIES, load_selection, seed_means, test_runs
from experiments.confirm import WINDOWS
from experiments.transfer import MIXES, RATES, TEST_SEEDS
from experiments.workload import SERVICE_PPS


def scaled_window(rate):
    """Cover the service time of 50 packets without changing the predictor clock."""
    return WINDOWS[0] * SERVICE_PPS // rate


def windows_for(rate):
    return tuple(dict.fromkeys((*WINDOWS, scaled_window(rate))))


def trace_statistics(points, queue, rate):
    """Describe the measured service spacing and event exposure for one run."""
    gaps = [
        (b.egress_ts_us - a.egress_ts_us) & CLOCK_MASK
        for a, b in pairwise(points)
        if a.qdepth and b.qdepth
    ]
    busy_gap = median(gaps) if gaps else None
    for event, ms, window in event_windows(points, queue, windows_for(rate), include_same_us=True):
        yield {
            "seq": event.port_seq,
            "window_ms": ms,
            "points": len(window),
            "scaled": int(ms == scaled_window(rate)),
            "busy_gap_us": busy_gap,
        }


def compare_rate(root, rate, cfg, selected):
    directory = root / str(rate)
    windows = windows_for(rate)
    policies = sorted(set(selected.values()))
    runs = []
    summary = []
    exposure = []
    for mix in MIXES:
        folder = directory / mix
        tested = test_runs(folder, cfg, policies, seeds=TEST_SEEDS, windows=windows)
        runs.extend(tested)
        for seed in TEST_SEEDS:
            points = [p for p in read_t1(folder / f"test-{seed}") if p.switch_id == 2]
            for row in trace_statistics(points, cfg["queue"], rate):
                exposure.append(dict(service_pps=rate, mix=mix, seed=seed, **row))
        for row in report(tested, selected, windows, None, "include", FAMILIES):
            summary.append(dict(service_pps=rate, mix=mix, **row))
    pooled = list(seed_means(runs))
    write_results(directory / "heldout.csv", pooled, "include")
    for row in report(pooled, selected, windows, None, "include", FAMILIES):
        summary.append(dict(service_pps=rate, mix="pooled", **row))
    return summary, exposure


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    # Keep every family at 1% and both depth-dependent families across budgets.
    choices = load_selection(root, cfg)
    selected = {
        key: p for key, p in choices.items() if key[0] == 1.0 or p.name in ("gated", "levelgated")
    }
    comparison = []
    exposure = []
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = [pool.submit(compare_rate, root, rate, cfg, selected) for rate in RATES]
        for job in jobs:
            scores, counts = job.result()
            comparison.extend(scores)
            exposure.extend(counts)
    write_csv(root / "comparison.csv", comparison)
    write_csv(root / "exposure.csv", exposure)
    write_csv(
        root / "scaled.csv",
        (row for row in comparison if row["window_ms"] == scaled_window(row["service_pps"])),
    )
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
