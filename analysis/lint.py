"""Replay LINT Algorithm 1 for queue depth on paired T1 traces.

Chowdhury, Boutaba and François, IFIP/IEEE IM 2021, Sections III-B and IV-A.
https://dl.ifip.org/db/conf/im/im2021/211967.pdf
"""

import argparse
import csv
import random
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean
from typing import NamedTuple

import yaml

from analysis.baselines import BUDGETS, WORKLOADS
from analysis.compare import write_csv
from analysis.frontier import Point, frontier, weights
from analysis.gap_model import group
from analysis.generalization import paired_interval
from analysis.reconstruction import CLOCK_MASK, event_windows
from analysis.replay import link_bytes, load_trace
from analysis.shapes import expectation
from control.generate_p4_params import ROOT
from experiments.transfer import RATES


class Setting(NamedTuple):
    alpha: float
    delta: float
    epsilon: float = 0.0
    bits: int | None = None


ALPHAS = (0.5, 0.25, 0.125, 0.0625)
DELTAS = tuple(1 / d for d in (64, 32, 16, 8, 4, 2))
PUBLISHED = tuple(Setting(0.5, d) for d in DELTAS)
EXTENDED = tuple(Setting(a, d / 256) for a in ALPHAS for d in range(1, 257))
FLOOR = tuple(
    Setting(a, d, e / 4) for a in ALPHAS for d in DELTAS for e in range(1, 17)
)
GRID = EXTENDED + FLOOR
WIDTHS = (50, 25, 10)


def estimates(points, setting, silence):
    """Yield the report flag and estimates from reported EWMA and last value."""
    alpha, delta, epsilon, bits = setting
    scale = None if bits is None else 1 << bits
    retain = 1 - alpha
    first = points[0]
    device = collector = last = first.qdepth
    sent = first.egress_ts_us
    yield True, last, last
    for p in points[1:]:
        q = p.qdepth
        device = retain * device + alpha * q
        if scale is not None:
            # Dyadic alpha makes truncating the weighted sum exact at T1 depths.
            # This is S + ((q - S) >> m) in scaled units with arithmetic shift.
            device = int(device * scale) / scale
        if (
            abs(device - collector) > max(epsilon, delta * device)
            or ((p.egress_ts_us - sent) & CLOCK_MASK) >= silence
        ):
            collector = retain * collector + alpha * q
            if scale is not None:
                collector = int(collector * scale) / scale
            last = q
            sent = p.egress_ts_us
            yield True, q, q
        else:
            yield False, collector, last


def replay(trace, setting, silence, *, breakdown=False):
    upstream = estimates(trace.upstream, setting, silence)
    downstream = estimates(trace.bottleneck, setting, silence)
    total = upstream_bytes = upstream_zero = downstream_zero = 0
    ewma, hold = [], []
    for (a, _, _), (b, predicted, last), p in zip(
        upstream, downstream, trace.bottleneck, strict=True
    ):
        cost = link_bytes(a, b)
        total += cost
        if breakdown:
            first = link_bytes(a, False)
            upstream_bytes += first
            if trace.upstream[p.port_seq - 1].qdepth == 0:
                upstream_zero += first
            if p.qdepth == 0:
                downstream_zero += cost - first
        ewma.append(abs(p.qdepth - predicted))
        hold.append(abs(p.qdepth - last))
    costs = (
        dict(
            cost=total,
            upstream=upstream_bytes,
            upstream_zero=upstream_zero,
            downstream_zero=downstream_zero,
        )
        if breakdown
        else dict(cost=total)
    )
    return {k: 100 * v / trace.original_bytes for k, v in costs.items()}, ewma, hold


def windows(trace, cfg, widths):
    for crossing, ms, window in event_windows(
        trace.bottleneck, cfg["queue"], widths, include_same_us=True
    ):
        end = crossing.port_seq - 1
        yield end, ms, slice(end - len(window), end)


def tune_run(source, rate, seed):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    trace = load_trace(source / str(rate) / f"calibrate-{seed}")
    spans = [span for _, _, span in windows(trace, cfg, (50,))]
    scores = []
    for setting in GRID:
        costs, ewma, hold = replay(trace, setting, cfg["freshness"]["max_silence_us"])
        scores.append(
            (
                costs["cost"],
                fmean(fmean(ewma[s]) for s in spans),
                fmean(fmean(hold[s]) for s in spans),
            )
        )
    return scores


def tune(root, sources, workers):
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (name, rate): [
                pool.submit(tune_run, source, rate, seed) for seed in WORKLOADS[name][0]
            ]
            for name, source in sources.items()
            for rate in RATES
        }
        rows = []
        for (name, rate), tasks in jobs.items():
            runs = [job.result() for job in tasks]
            for setting, *values in zip(GRID, *runs, strict=True):
                cost, ewma, hold = map(fmean, zip(*values, strict=True))
                rows.append(
                    dict(
                        workload=name,
                        service_pps=rate,
                        **setting._asdict(),
                        cost=cost,
                        ewma=ewma,
                        hold=hold,
                    )
                )
            print("Tuned", name, rate, flush=True)
    write_csv(root / "tuning.csv", rows)
    return rows


def choices(points, hull):
    """Keep the cheapest measured endpoint even if it misses every budget."""
    yield "minimum", [(hull[0], 1.0)]
    for cap in BUDGETS:
        if hull[0].cost <= cap <= hull[-1].cost:
            yield f"mixture-{cap:.2f}", weights(hull, cap)
        feasible = [p for p in points if p.cost <= cap]
        if feasible:
            best = min(feasible, key=lambda p: (p.mae, p.cost, p.label))
            yield f"single-{cap:.2f}", [(best, 1.0)]


def freeze(root, rows):
    records, ranges = [], []
    plans = defaultdict(dict)
    for (workload, rate), data in group(rows, "workload", "service_pps").items():
        by_setting = {Setting(*(r[k] for k in Setting._fields)): r for r in data}
        for family, candidates in (
            ("published", PUBLISHED),
            ("extended", EXTENDED),
            ("floor", FLOOR),
        ):
            for decoder in ("ewma", "hold"):
                points = [
                    Point(by_setting[s]["cost"], by_setting[s][decoder], s)
                    for s in candidates
                ]
                hull = frontier(points)
                keys = dict(
                    workload=workload, service_pps=rate, family=family, decoder=decoder
                )
                ranges.append(
                    dict(
                        **keys,
                        minimum=hull[0].cost,
                        maximum=max(p.cost for p in points),
                        efficient_max=hull[-1].cost,
                        candidates=len(points),
                    )
                )
                selections = list(choices(points, hull))
                if family == "published" and decoder == "ewma":
                    for p in points:
                        label = f"delta-1/{int(1/p.label.delta)}"
                        selections.append((label, [(p, 1.0)]))
                        for variant, bits in (("q8", 8), ("integer", 0)):
                            s = p.label._replace(bits=bits)
                            plans[workload, rate][label, variant, decoder] = {s: 1.0}
                            records.append(
                                dict(
                                    keys,
                                    family=variant,
                                    plan=label,
                                    **s._asdict(),
                                    probability=1.0,
                                    tune_cost=None,
                                    tune_mae=None,
                                )
                            )
                for plan, pair in selections:
                    plans[workload, rate][plan, family, decoder] = {
                        p.label: w for p, w in pair
                    }
                    for p, prob in pair:
                        records.append(
                            dict(
                                **keys,
                                plan=plan,
                                **p.label._asdict(),
                                probability=prob,
                                tune_cost=p.cost,
                                tune_mae=p.mae,
                            )
                        )
    write_csv(root / "ranges.csv", ranges)
    write_csv(root / "plans.csv", records)
    return plans


def score(trace, cfg, spans, setting):
    values, ewma, hold = replay(
        trace, setting, cfg["freshness"]["max_silence_us"], breakdown=True
    )
    for name, errors in (("ewma", ewma), ("hold", hold)):
        for ms in WIDTHS:
            values[f"{name}{ms}"] = fmean(
                fmean(fmean(errors[s]) for s in windows)
                for windows in spans[ms].values()
            )
    return values


def evaluate_run(source, name, rate, seed, plans):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    folder = source / str(rate) / f"test-{seed}"
    trace = load_trace(folder)
    with (folder / "trains.csv").open(newline="") as stream:
        kinds = [
            r["kind"] for r in csv.DictReader(stream) for _ in range(int(r["count"]))
        ]
    spans = {ms: defaultdict(list) for ms in WIDTHS}
    for end, ms, span in windows(trace, cfg, WIDTHS):
        spans[ms][kinds[end]].append(span)
    if set(spans[50]) != set(WORKLOADS[name][2]):
        raise ValueError(f"missing traffic pattern at {folder}")
    settings = {s for plan in plans.values() for s in plan}
    metrics = {s: score(trace, cfg, spans, s) for s in settings}
    result = []
    for (plan, family, decoder), pair in plans.items():
        # Both decoders consume the same complete report stream before averaging.
        values = expectation(metrics, pair)
        row = dict(
            workload=name,
            service_pps=rate,
            seed=seed,
            plan=plan,
            family=family,
            events=sum(map(len, spans[50].values())),
            **{k: values[k] for k in COSTS},
        )
        for variant in (("ewma", "frozen") if decoder == "ewma" else ("hold",)):
            prefix = "ewma" if variant == "ewma" else "hold"
            result.append(
                dict(
                    row,
                    decoder=variant,
                    **{f"mae{ms}": values[f"{prefix}{ms}"] for ms in WIDTHS},
                )
            )
    return result


COSTS = ("cost", "upstream", "upstream_zero", "downstream_zero")
METRICS = ("mae50", "mae25", "mae10", "cost")


def test_all(root, sources, plans, workers):
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = [
            pool.submit(evaluate_run, source, name, rate, seed, plans[name, rate])
            for name, source in sources.items()
            for rate in RATES
            for seed in WORKLOADS[name][1]
        ]
        rows = [r for job in jobs for r in job.result()]
    write_csv(root / "seeds.csv", rows)
    return rows


def controls(baselines):
    """Read the frozen baseline test scores with equal weight for traffic patterns."""
    index = {}
    for name in WORKLOADS:
        with (baselines / name / "seeds.csv").open(newline="") as stream:
            rows = [
                r
                for r in csv.DictReader(stream)
                if r["family"] in ("gated", "ratelevel") and r["service_pps"] != "all"
            ]
        for (rate, seed, plan, family), data in group(
            rows, "service_pps", "seed", "plan", "family"
        ).items():
            index[name, int(rate), int(seed), plan, family] = {
                k: fmean(float(r[k]) for r in data) for k in METRICS
            }
    return index


def bootstrap(rows, reference, metric):
    """Stratify by workload and keep each seed paired across all included rates."""
    rng = random.Random(2027)
    strata = []
    for data in group(rows, "workload").values():
        by_seed = group(data, "seed")
        values = [
            fmean(r[metric] - reference(r)[metric] for r in sample)
            for sample in by_seed.values()
        ]
        # Cells carry equal weight even when a workload lacks one feasible rate.
        mass = len(data) / len(rows)
        strata.append(
            [mass * fmean(values)]
            + [
                mass * sum(rng.choices(values, k=len(values))) / len(values)
                for _ in range(5000)
            ]
        )
    return paired_interval([sum(draw) for draw in zip(*strata, strict=True)])


def summary(rows, baselines):
    reference = controls(baselines)
    means, gaps = [], []
    for (plan, family), data in group(rows, "plan", "family").items():
        by_decoder = group(data, "decoder")
        by_run = {
            (r["workload"], r["service_pps"], r["seed"], r["decoder"]): r for r in data
        }
        for (decoder,), sample in by_decoder.items():
            groups = group(sample, "workload", "service_pps")
            for r in sample:
                groups[r["workload"], "all"].append(r)
            groups["all", "all"] = sample
            for (workload, rate), subset in groups.items():
                keys = dict(
                    plan=plan,
                    family=family,
                    decoder=decoder,
                    workload=workload,
                    service_pps=rate,
                    runs=len(subset),
                    events=sum(r["events"] for r in subset),
                )
                totals = {
                    k: fmean(r[k] for r in subset)
                    for k in (*COSTS, "mae50", "mae25", "mae10")
                }
                if not plan.startswith(("mixture-", "single-")):
                    means.append(dict(**keys, **totals))
                    continue
                targets = ["gated", "ratelevel"]
                if decoder == "frozen":
                    targets.append("ewma")
                elif decoder == "hold":
                    targets.append("frozen")
                for target in targets:

                    def paired(r, target=target):
                        key = r["workload"], r["service_pps"], r["seed"]
                        if target in ("gated", "ratelevel"):
                            return reference[*key, plan, target]
                        return by_run[*key, target]

                    for metric in METRICS:
                        control = fmean(paired(r)[metric] for r in subset)
                        if target in ("gated", "ratelevel"):
                            totals[target + "_" + metric] = control
                        if rate == "all" and plan.endswith("-1.00"):
                            gaps.append(
                                dict(
                                    **keys,
                                    reference=target,
                                    metric=metric,
                                    **bootstrap(subset, paired, metric),
                                )
                            )
                means.append(dict(**keys, **totals))
    for r in means:
        for family in ("gated", "ratelevel"):
            for metric in METRICS:
                r.setdefault(family + "_" + metric, None)
    return means, gaps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    for name in ("holds", "fanin", "retune", "batches", "hybrid"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="lint-", dir=ROOT / "build"))
    print(root, flush=True)
    training = {"holds": args.holds, "fanin": args.fanin, "batches": args.batches}
    tests = {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid}
    plans = freeze(root, tune(root, training, args.workers))
    print("Replaying frozen settings", flush=True)
    rows = test_all(root, tests, plans, args.workers)
    means, gaps = summary(rows, args.baselines)
    write_csv(root / "summary.csv", means)
    write_csv(root / "differences.csv", gaps)


if __name__ == "__main__":
    main()
