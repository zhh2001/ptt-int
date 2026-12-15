"""Measure pre-crossing queue reconstruction from a T1 observation run."""

import argparse
import csv
from collections import defaultdict, deque
from pathlib import Path
from statistics import fmean
from typing import NamedTuple

import yaml

from control.generate_p4_params import ROOT

CLOCK_MASK = (1 << 48) - 1


class Dequeue(NamedTuple):
    switch_id: int
    egress_port: int
    port_seq: int
    egress_ts_us: int
    qdepth: int
    sample: int | None


def read_t1(run):
    """Join receiver reports to the lossless T1 stream in switch dequeue order."""
    reports = {}
    with (run / "telemetry.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            key = int(row["switch_id"]), int(row["egress_port"]), int(row["packet_num"])
            reports[key] = int(row["hop_ts_low_us"]), int(row["qdepth"])

    with (run / "queue_trace.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            key = int(row["switch_id"]), int(row["egress_port"]), int(row["port_seq"])
            ts = int(row["egress_ts_us"])
            report = reports.pop(key, None)
            if report is not None and report[0] != (ts & 0xFFFFFFFF):
                raise ValueError(f"T1 hop timestamp mismatch at {key}")
            yield Dequeue(*key, ts, int(row["qdepth"]), report[1] if report else None)
    if reports:
        raise ValueError(f"unmatched T1 hop at {next(iter(reports))}")


def mark_crossings(dequeues, queue):
    """Mark the first high dequeue on each port until it drops below release."""
    threshold = queue["event_threshold_packets"]
    release = queue["release_threshold_packets"]
    active = set()
    for point in dequeues:
        port = point.switch_id, point.egress_port
        crossing = point.qdepth >= threshold and port not in active
        if crossing:
            active.add(port)
        elif point.qdepth < release:
            active.discard(port)
        yield point, crossing


def reconstruction_errors(dequeues, queue):
    """Keep the last recorded depth for each port, including zero-depth samples."""
    estimates = {}
    for point, crossing in mark_crossings(dequeues, queue):
        port = point.switch_id, point.egress_port
        if point.sample is not None:
            estimates[port] = point.sample
        estimate = estimates.get(port)
        error = None if estimate is None else abs(point.qdepth - estimate)
        yield point, crossing, error


class Metrics(NamedTuple):
    points: int
    covered_points: int
    coverage: float | None
    mae_packets: float | None
    nmae: float | None


def score(errors, capacity):
    """Score one event on covered points and retain its full denominator."""
    covered = [error for error in errors if error is not None]
    coverage = len(covered) / len(errors) if errors else None
    mae = fmean(covered) if covered else None
    nmae = mae / capacity if mae is not None else None
    return Metrics(len(errors), len(covered), coverage, mae, nmae)


def event_windows(dequeues, queue, windows_ms, *, include_same_us):
    """Pair earlier dequeues with their causal errors for each crossing."""
    history = defaultdict(deque)
    span = max(windows_ms) * 1000
    min_age = 0 if include_same_us else 1
    for point, crossing, error in reconstruction_errors(dequeues, queue):
        previous = history[point.switch_id, point.egress_port]
        now = point.egress_ts_us
        while previous and ((now - previous[0][0].egress_ts_us) & CLOCK_MASK) > span:
            previous.popleft()
        if crossing:
            for ms in windows_ms:
                yield point, ms, [
                    (p, value)
                    for p, value in previous
                    if min_age <= ((now - p.egress_ts_us) & CLOCK_MASK) <= ms * 1000
                ]
        previous.append((point, error))


def measure_events(dequeues, queue, windows_ms, *, include_same_us):
    for point, ms, window in event_windows(
        dequeues, queue, windows_ms, include_same_us=include_same_us
    ):
        yield point, ms, score([error for _, error in window], queue["capacity_packets"])


def summarize(events):
    """Give each scored event equal weight, and pool counts for point coverage."""
    points = sum(e.points for e in events)
    covered = sum(e.covered_points for e in events)
    scored = [e for e in events if e.mae_packets is not None]
    return len(scored), Metrics(
        points,
        covered,
        covered / points if points else None,
        fmean(e.mae_packets for e in scored) if scored else None,
        fmean(e.nmae for e in scored) if scored else None,
    )


def analyze(run, queue, windows_ms, same_us):
    by_window = {ms: [] for ms in windows_ms}
    events = list(
        measure_events(
            read_t1(run), queue, by_window.keys(), include_same_us=same_us == "include"
        )
    )
    with (run / "reconstruction_events.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "switch_id",
                "egress_port",
                "event_seq",
                "event_ts_us",
                "event_qdepth",
                "window_ms",
                "same_us",
                *Metrics._fields,
            ]
        )
        for event, ms, metrics in events:
            writer.writerow(
                [
                    event.switch_id,
                    event.egress_port,
                    event.port_seq,
                    event.egress_ts_us,
                    event.qdepth,
                    ms,
                    same_us,
                    *metrics,
                ]
            )
            by_window[ms].append(metrics)

    with (run / "reconstruction_summary.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["window_ms", "same_us", "events", "scored_events", *Metrics._fields]
        )
        for ms, results in by_window.items():
            scored, metrics = summarize(results)
            writer.writerow([ms, same_us, len(results), scored, *metrics])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="directory produced by make t1-observe")
    parser.add_argument("--config", type=Path, default=ROOT / "config/default.yaml")
    parser.add_argument("--window-ms", type=int, nargs="+", required=True)
    parser.add_argument(
        "--same-us",
        choices=("include", "exclude"),
        required=True,
        help="how to treat earlier dequeues in the microsecond of the crossing",
    )
    args = parser.parse_args()
    if min(args.window_ms) <= 0:
        parser.error("window lengths must be positive")
    try:
        queue = yaml.safe_load(args.config.read_text())["queue"]
        analyze(args.run, queue, args.window_ms, args.same_us)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    print(args.run / "reconstruction_summary.csv")


if __name__ == "__main__":
    main()
