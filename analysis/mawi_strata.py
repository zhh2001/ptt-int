"""Decompose frozen MAWI replay errors by additional within-segment time dilation."""

import argparse
from collections import defaultdict
from math import fsum
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES
from analysis.gap_model import group
from analysis.generalization import average, paired_interval
from analysis.mawi import MODES, replay_date
from analysis.online import seed_draws
from analysis.queue_queries import WINDOWS, band_totals, event_levels
from analysis.shapes import expectation
from analysis.window_tuning import candidates
from experiments.mawi import SIZE, TEST
from experiments.transfer import RATES

METRICS = ("lower", "upper", "mae")
BASE = "base"
STRETCHED = "stretched"


def crossing_scores(runs, queue, plans):
    """Mix complete policy histories at each observed crossing of a shared trace."""
    by_seq = defaultdict(lambda: defaultdict(dict))
    for policy, run in runs.items():
        for seq, ms, levels in event_levels(run.points, queue):
            by_seq[seq][ms][policy] = band_totals(
                ((level, row["wrong"]) for level, row in levels.items()),
                queue["release_threshold_packets"],
                queue["event_threshold_packets"],
            )
    for seq, windows in by_seq.items():
        for mode in MODES:
            for family in FAMILIES:
                weights = plans[f"{mode}-50", family]
                scores = {ms: expectation(windows[ms], weights) for ms in WINDOWS}
                scores["joint"] = average(list(scores.values()))
                for ms, values in scores.items():
                    yield dict(seq=seq, study=mode, family=family, window_ms=ms, **values)


def crossings(folder, cfg, plans, date, rate):
    """Assign the segment only after scoring the unbroken history."""
    _, _, _, dilation, runs = replay_date(folder, cfg, plans, rate, date)
    for row in crossing_scores(runs, cfg["queue"], plans):
        seq = row.pop("seq")
        segment = (seq - 1) // SIZE
        yield dict(
            date=date,
            service_pps=rate,
            segment=segment + 1,
            seq=seq,
            dilation=dilation[segment],
            **row,
        )


def split_rates(data, common_only):
    """Intersect the segment IDs within a date, before comparing policy gaps."""
    by_rate = {rate: [] for rate in RATES}
    for row in data:
        by_rate[row["service_pps"]].append(row)
    if any(not rows for rows in by_rate.values()):
        raise ValueError("expected at least one crossing at each rate")
    if common_only:
        common = set.intersection(*({r["segment"] for r in rows} for rows in by_rate.values()))
    parts = {rate: {BASE: [], STRETCHED: []} for rate in RATES}
    for rate, rows in by_rate.items():
        for row in rows:
            if common_only and row["segment"] not in common:
                continue
            label = STRETCHED if row["dilation"] > 1 else BASE
            parts[rate][label].append(row)
    return parts


def strata(rows, *, metrics=METRICS):
    """Use paired dates for conditional means and all dates for additive contributions."""
    fields = ("date", "study", "window_ms", "family")
    for key, data in group(rows, *fields).items():
        full = split_rates(data, False)
        common = split_rates(data, True)
        for analysis, parts in (("paired", full), ("common", common), ("contribution", full)):
            additive = analysis == "contribution"
            if not additive and any(not part for p in parts.values() for part in p.values()):
                continue
            for rate, split in parts.items():
                total = len(split[BASE]) + len(split[STRETCHED])
                for metric in metrics:
                    values = {
                        k: fsum(r[metric] for r in part) / (total if additive else len(part))
                        for k, part in split.items()
                    }
                    if additive:
                        values["total"] = values[BASE] + values[STRETCHED]
                    else:
                        values["contrast"] = values[STRETCHED] - values[BASE]
                    for label, value in values.items():
                        yield dict(
                            zip(fields, key),
                            analysis=analysis,
                            service_pps=rate,
                            metric=metric,
                            stratum=label,
                            base_events=len(split[BASE]),
                            stretched_events=len(split[STRETCHED]),
                            value=value,
                        )


KEYS = ("analysis", "study", "window_ms", "metric", "stratum")
COUNTS = ("base_events", "stretched_events")


def date_gaps(rows, *, families=FAMILIES, keys=KEYS, counts=COUNTS):
    """Pair policy scores by date and rate, giving each rate equal weight."""
    for key, data in group(rows, *keys, "date").items():
        cells = {(r["family"], r["service_pps"]): r for r in data}
        for rate in (*RATES, "all"):
            rates = RATES if rate == "all" else (rate,)
            p, d = [fmean(cells[f, r]["value"] for r in rates) for f in families]
            yield dict(
                zip((*keys, "date"), key),
                service_pps=rate,
                **{k: sum(cells[families[0], r][k] for r in rates) for k in counts},
                **{families[0]: p, families[1]: d},
                difference=d - p,
            )


def summarize(rows, *, keys=(*KEYS, "service_pps"), counts=COUNTS, families=FAMILIES):
    """Resample whole dates and omit one whole date at a time."""
    draws = {}
    for key, data in group(rows, *keys).items():
        gaps = {r["date"]: r["difference"] for r in data}
        dates = tuple(sorted(gaps))
        if dates not in draws:
            draws[dates] = seed_draws({"mawi": dates})["mawi"]
        boot = [fmean(gaps[d] for d in sample) for sample in draws[dates]]
        loo = [fmean(gaps[d] for d in dates if d != held) for held in dates]
        yield dict(
            zip(keys, key),
            dates=len(dates),
            **{k: sum(r[k] for r in data) for k in counts},
            **{f: fmean(r[f] for r in data) for f in families},
            **paired_interval([fmean(gaps.values()), *boot]),
            loo_min=min(loo),
            loo_max=max(loo),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed MAWI experiment")
    args = parser.parse_args()
    root = args.directory
    folder = root / "mawi"
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(folder, cfg, grid_factory=candidates)
    events = [
        row
        for date in TEST
        for rate in RATES
        for row in crossings(folder, cfg, plans[rate], date, rate)
    ]
    output = root / "strata"
    output.mkdir(exist_ok=True)
    write_csv(output / "events.csv", events)
    daily = list(date_gaps(strata(events)))
    write_csv(output / "daily.csv", daily)
    write_csv(output / "summary.csv", summarize(daily))


if __name__ == "__main__":
    main()
