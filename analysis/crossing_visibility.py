"""Locate threshold crossings from received records and score against complete T1 logs."""

import argparse
import csv
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import write_csv
from analysis.gap_model import group
from analysis.reconstruction import CLOCK_MASK, mark_crossings
from analysis.replay import load_trace


def alarms(points, queue):
    """Only reported depths can arm or fire the receiver's detector."""
    reported = (p._replace(qdepth=p.sample) for p in points if p.sample is not None)
    return (p for p, hit in mark_crossings(reported, queue) if hit)


def match_events(points, queue):
    """Match at most one alarm per true excursion, excluding its release departure."""
    reported = {p.port_seq for p in alarms(points, queue)}
    active = None
    for p, hit in mark_crossings(points, queue):
        if hit:
            active = p
        if p.qdepth < queue["release_threshold_packets"] and active is not None:
            yield event(active, None)
            active = None
        if p.port_seq in reported:
            yield event(active, p)
            active = None
    if active is not None:
        yield event(active, None)


def event(start, alarm):
    lag = delay = None
    if start is None:
        outcome = "extra"
    elif alarm is None:
        outcome = "missed"
    else:
        lag = alarm.port_seq - start.port_seq
        delay = (alarm.egress_ts_us - start.egress_ts_us) & CLOCK_MASK
        outcome = "late" if lag else "immediate"
    return {
        "crossing_seq": start.port_seq if start else None,
        "alarm_seq": alarm.port_seq if alarm else None,
        "outcome": outcome,
        "lag_packets": lag,
        "delay_us": delay,
    }


def describe(events):
    """Pool event counts. Latency summaries condition on late detections only."""
    counts = Counter(r["outcome"] for r in events)
    detected = counts["late"] + counts["immediate"]
    total = detected + counts["missed"]
    result = {
        "crossings": total,
        "immediate": counts["immediate"],
        "late": counts["late"],
        "missed": counts["missed"],
        "extra": counts["extra"],
        "coverage_pct": 100 * detected / total if total else None,
        "immediate_pct": 100 * counts["immediate"] / total if total else None,
    }
    for field in ("delay_us", "lag_packets"):
        late = sorted(r[field] for r in events if r["outcome"] == "late")
        result[f"mean_{field}"] = fmean(late) if late else None
        result[f"p95_{field}"] = late[ceil(0.95 * len(late)) - 1] if late else None
        result[f"max_{field}"] = late[-1] if late else None
    return result


def collect(source):
    with (source / "schedule.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            folder = source / row["workload"] / row["service_pps"] / row["family"]
            queue = yaml.safe_load((folder / "config.yaml").read_text())["queue"]
            trace = load_trace(folder / f"test-{row['seed']}")
            for result in match_events(trace.bottleneck, queue):
                yield {**row, **result}


def summary(rows):
    for fields in ((), ("workload",), ("service_pps",), ("workload", "service_pps")):
        for (family, *key), data in group(rows, "family", *fields).items():
            cell = {"workload": "all", "service_pps": "all"}
            cell.update(zip(fields, key, strict=True))
            yield dict(family=family, **cell, **describe(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deployments", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    events = list(collect(args.deployments))
    write_csv(args.output / "alarms.csv", events)
    write_csv(args.output / "visibility.csv", summary(events))


if __name__ == "__main__":
    main()
