"""Measure the marginal reconstruction value of each bottleneck report."""

import argparse
import tempfile
from itertools import pairwise
from pathlib import Path

from analysis.applicability import extract, frozen_runs, prior_errors, summarize
from analysis.compare import write_csv
from analysis.diagnosis import FAMILIES
from analysis.reconstruction import event_windows
from analysis.shapes import expectation
from control.generate_p4_params import ROOT


def report_values(points, prior, start, stop):
    """Return immediate and later absolute error saved, in packet-departures."""
    reports = [i for i in range(max(1, start), stop) if points[i].sample is not None]
    for j, end in pairwise([*reports, stop]):
        # Removing j restores the preceding record only until the next report.
        current = points[j].sample
        previous = current - prior[j]
        distance = abs(prior[j])
        direction = 1 if current >= previous else -1
        later = 0
        predicted = 0
        for i in range(j + 1, end):
            q = points[i].qdepth
            later += abs(q - previous) - abs(q - current)
            retained = min(distance, max(0, direction * (q - previous)))
            predicted += 2 * retained - distance
        if predicted != later:
            raise ValueError(f"report value mismatch at departure {j + 1}")
        yield distance, later


def event_metrics(values, size):
    """Average over a uniformly chosen removable report within one event."""
    values = list(values)
    n = len(values)
    if not n:
        raise ValueError("event has no removable bottleneck report")
    net = [now + later for now, later in values]
    return {
        "reports": n,
        "beneficial": sum(g > 0 for g in net) / n,
        "neutral": net.count(0) / n,
        "harmful": sum(g < 0 for g in net) / n,
        "immediate": sum(now for now, _ in values) / (n * size),
        "later": sum(later for _, later in values) / (n * size),
        "gain": sum(net) / (n * size),
    }


def trace_rows(directory, cfg, rate, plans, workload, seed):
    choices = {f: plans["mixture", f] for f in FAMILIES}
    trace, kinds, runs = frozen_runs(directory, cfg, rate, choices)
    prior = {p: prior_errors(run) for p, run in runs.items()}
    for crossing, _, window in event_windows(
        trace.bottleneck, cfg["queue"], (50,), include_same_us=True
    ):
        stop = crossing.port_seq - 1
        start = stop - len(window)
        metrics = {
            p: event_metrics(report_values(run.points, prior[p], start, stop), len(window))
            for p, run in runs.items()
        }
        row = {
            "mode": "mixture",
            "segment": "50ms",
            "workload": workload,
            "seed": seed,
            "service_pps": rate,
            "kind": kinds[stop],
            "seq": crossing.port_seq,
            "instances": sum(r["reports"] for r in metrics.values()),
        }
        for family, probabilities in choices.items():
            values = expectation(metrics, probabilities)
            row.update({family + "_" + k: v for k, v in values.items()})
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    for name in ("holds", "retune", "hybrid"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    sources = {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid}
    root = Path(tempfile.mkdtemp(prefix="report-value-", dir=ROOT / "build"))
    print(root, flush=True)
    rows = list(extract(args.baselines, sources, trace_rows))
    write_csv(root / "events.csv", rows)
    instances = sum(r.pop("instances") for r in rows)
    print(f"{len(rows)} events, {instances} report instances across configurations")
    write_csv(root / "summary.csv", summarize(rows))


if __name__ == "__main__":
    main()
