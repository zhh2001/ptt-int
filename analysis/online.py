"""Compare paired online deployments and cross-replay both observed T1 trajectories."""

import argparse
import csv
import random
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import bootstrap_interval, write_csv
from analysis.gap_model import group
from analysis.generalization import paired_interval
from analysis.reconstruction import measure_events
from analysis.replay import load_trace, online_policy, replay
from control.generate_p4_params import ROOT
from experiments.online import FAMILIES, RATES, SEEDS
from experiments.refined import RATES as REFINED_RATES
from experiments.refined import SEEDS as REFINED_SEEDS

WINDOWS = (50, 25, 10)
MEASURES = ("mae50", "mae25", "mae10", "cost")
PAIR = ("workload", "service_pps", "seed")
FIELDS = ("deployed", "fixed", "residual")


def event_means(values):
    """Average crossings within each pattern, then weight patterns equally."""
    return fmean(fmean(errors) for errors in values.values())


def score_trace(folder, configs, deployed, **keys):
    trace = load_trace(folder)
    with (folder / "trains.csv").open(newline="") as stream:
        kinds = [
            r["kind"] for r in csv.DictReader(stream) for _ in range(int(r["count"]))
        ]
    if len(kinds) != len(trace.bottleneck):
        raise ValueError(f"{folder}: inconsistent packet count")
    results, events = [], []
    for family in FAMILIES:
        cfg = configs[family]
        actual = family == deployed
        policy = online_policy(cfg)
        if policy.name != family:
            raise ValueError(f"unexpected policy for {family}: {policy.label}")
        run = replay(trace, policy, cfg, verify=actual)
        # Use received records and measured bytes directly for the deployed sampler.
        points = trace.bottleneck if actual else run.points
        extra = trace.measured_bytes if actual else sum(run.extra_bytes)
        meta = dict(**keys, deployed=deployed, sampler=family)
        errors = {ms: defaultdict(list) for ms in WINDOWS}
        for p, ms, result in measure_events(
            points, cfg["queue"], WINDOWS, include_same_us=True
        ):
            if result.coverage != 1:
                raise ValueError(
                    f"{folder}: incomplete {ms} ms window before {p.port_seq}"
                )
            kind = kinds[p.port_seq - 1]
            errors[ms][kind].append(result.mae_packets)
            events.append(
                dict(
                    **meta,
                    kind=kind,
                    seq=p.port_seq,
                    window_ms=ms,
                    points=result.points,
                    mae=result.mae_packets,
                )
            )
        if set(errors[50]) != set(kinds):
            raise ValueError(f"{folder}: missing traffic pattern in crossing events")
        results.append(
            dict(
                **meta,
                packets=len(points),
                events=sum(map(len, errors[50].values())),
                reports=sum(p.sample is not None for p in points),
                extra_bytes=extra,
                cost=100 * extra / trace.original_bytes,
                **{f"mae{ms}": event_means(values) for ms, values in errors.items()},
            )
        )
    return results, events


def collect(root):
    with (root / "schedule.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            workload, rate, seed = (
                row["workload"],
                int(row["service_pps"]),
                int(row["seed"]),
            )
            cell = root / workload / str(rate)
            configs = {
                f: yaml.safe_load((cell / f / "config.yaml").read_text())
                for f in FAMILIES
            }
            deployed = row["family"]
            yield score_trace(
                cell / deployed / f"test-{seed}",
                configs,
                deployed,
                workload=workload,
                service_pps=rate,
                seed=seed,
                position=int(row["position"]),
            )


def contrasts(rows, metrics=MEASURES):
    """Subtract predictive from depth and average fixed-trace gaps symmetrically."""
    for key, data in group(rows, *PAIR).items():
        scores = {(r["deployed"], r["sampler"]): r for r in data}
        if len(data) != 4 or set(scores) != {(a, b) for a in FAMILIES for b in FAMILIES}:
            raise ValueError(f"incomplete deployment pair {key}")
        pred, depth = FAMILIES
        pp, pd = scores[pred, pred], scores[pred, depth]
        dp, dd = scores[depth, pred], scores[depth, depth]
        if pp["packets"] != dd["packets"] or pp["position"] == dd["position"]:
            raise ValueError(f"inconsistent deployment pair {key}")
        item = dict(
            zip(PAIR, key),
            first=pred if pp["position"] == 1 else depth,
            gated_events=pp["events"],
            ratelevel_events=dd["events"],
        )
        for metric in metrics:
            deployed = dd[metric] - pp[metric]
            fixed = ((pd[metric] - pp[metric]) + (dd[metric] - dp[metric])) / 2
            item[f"gated_{metric}"] = pp[metric]
            item[f"ratelevel_{metric}"] = dd[metric]
            item[f"deployed_{metric}"] = deployed
            item[f"fixed_{metric}"] = fixed
            item[f"residual_{metric}"] = deployed - fixed
        yield item


def seed_draws(seeds_by_workload):
    rng = random.Random(2027)
    return {
        w: [rng.choices(seeds, k=len(seeds)) for _ in range(5000)]
        for w, seeds in seeds_by_workload.items()
    }


def workload_gaps(pairs, seeds_by_workload):
    """Compare the two multiflow families to controlled queues on equal-weight queries."""
    groups = group(pairs, "workload", "seed")
    draws = seed_draws(seeds_by_workload)
    for field in ("deployed", "fixed"):
        column = f"{field}_joint"
        values = {}
        for w, seeds in seeds_by_workload.items():
            # Keep all three rates together, drawing each workload independently.
            means = {s: fmean(r[column] for r in groups[w, s]) for s in seeds}
            values[w] = [fmean(means.values())] + [
                fmean(means[s] for s in sample) for sample in draws[w]
            ]
        multiflow = [
            (a + b) / 2 for a, b in zip(values["fanin"], values["batches"], strict=True)
        ]
        gaps = [a - b for a, b in zip(multiflow, values["holds"], strict=True)]
        yield dict(
            contrast=field,
            multiflow_gap=multiflow[0],
            controlled_gap=values["holds"][0],
            **paired_interval(gaps),
        )


def first_pass(pair):
    return all(pair[f"{family}_retries"] == 0 for family in FAMILIES)


def high_rate_check(pairs):
    """Retain both deployments only when both succeeded on their first attempt."""
    rate = max(REFINED_RATES)
    for (name, speed), rows in group(pairs, "workload", "service_pps").items():
        if speed != rate:
            continue
        selected = [row for row in rows if first_pass(row)]
        for field in ("deployed", "fixed"):
            for metric in ("joint", "cost"):
                deltas = [r[f"{field}_{metric}"] for r in selected]
                n, gap, lo, hi = bootstrap_interval(deltas) if deltas else (0, None, None, None)
                yield dict(
                    workload=name,
                    service_pps=rate,
                    pairs=n,
                    metric=metric,
                    contrast=field,
                    difference=gap,
                    lo95=lo,
                    hi95=hi,
                )


def summarize(pairs, seeds_by_workload=SEEDS, metrics=MEASURES):
    """Resample complete seed pairs, keeping all rates together within workload."""
    draws = seed_draws(seeds_by_workload)
    grouped = group(pairs, "workload", "service_pps")
    for p in pairs:
        grouped[p["workload"], "all"].append(p)
    grouped["all", "all"] = pairs
    for (workload, rate), data in grouped.items():
        groups = group(data, "workload", "seed")
        meta = {
            "workload": workload,
            "service_pps": rate,
            "pairs": len(data),
            "gated_events": sum(r["gated_events"] for r in data),
            "ratelevel_events": sum(r["ratelevel_events"] for r in data),
        }
        if "gated_retries" in data[0]:
            for family in FAMILIES:
                key = f"{family}_retries"
                meta[key] = sum(r[key] for r in data)
            meta["first_pass_pairs"] = sum(map(first_pass, data))
        for metric in metrics:
            means = {
                f"{family}_deployed": fmean(r[f"{family}_{metric}"] for r in data)
                for family in FAMILIES
            }
            for field in FIELDS:
                column = f"{field}_{metric}"
                by_seed = {
                    key: fmean(r[column] for r in rows) for key, rows in groups.items()
                }
                strata = [
                    [fmean(by_seed[w, s] for s in sample) for sample in draws[w]]
                    for w in seeds_by_workload
                    if workload in (w, "all")
                ]
                values = [fmean(r[column] for r in data)] + [
                    fmean(t) for t in zip(*strata, strict=True)
                ]
                yield dict(
                    **meta,
                    metric=metric,
                    contrast=field,
                    **means,
                    **paired_interval(values),
                )


def rate_shifts(pairs):
    """Estimate the change in each gap with both rates paired by seed."""
    low, high = RATES
    for workload, rows in group(pairs, "workload").items():
        rates = {
            seed: {r["service_pps"]: r for r in data}
            for seed, data in group(rows, "seed").items()
        }
        for metric in MEASURES:
            for field in FIELDS:
                column = f"{field}_{metric}"
                shifts = [r[high][column] - r[low][column] for r in rates.values()]
                n, mean, lo, hi = bootstrap_interval(shifts)
                yield {
                    "workload": workload[0],
                    "metric": metric,
                    "contrast": field,
                    "seeds": n,
                    "difference": mean,
                    "lo95": lo,
                    "hi95": hi,
                }


def analyze(root, output, *, refined=False):
    seeds_by_workload = REFINED_SEEDS if refined else SEEDS
    rates = REFINED_RATES if refined else RATES
    metrics = ("joint", *MEASURES) if refined else MEASURES
    scores, events = [], []
    for results, crossings in collect(root):
        scores.extend(results)
        events.extend(crossings)
    if refined:
        # Score each history once for each query before taking paired differences.
        for row in scores:
            row["joint"] = (row["mae50"] + row["mae10"]) / 2
    pairs = list(contrasts(scores, metrics))
    expected = {
        (w, r, s) for w, seeds in seeds_by_workload.items() for r in rates for s in seeds
    }
    if set(group(pairs, *PAIR)) != expected:
        raise ValueError("incomplete set of online deployment pairs")
    if refined:
        for pair in pairs:
            folder = root / pair["workload"] / str(pair["service_pps"])
            for family in FAMILIES:
                retries = (folder / family).glob(f"failed-*-test-{pair['seed']}")
                pair[f"{family}_retries"] = sum(1 for _ in retries)
    write_csv(output / "scores.csv", scores)
    write_csv(output / "events.csv", events)
    write_csv(output / "pairs.csv", pairs)
    write_csv(output / "summary.csv", summarize(pairs, seeds_by_workload, metrics))
    if refined:
        write_csv(output / "workloads.csv", workload_gaps(pairs, seeds_by_workload))
        write_csv(output / "first-pass.csv", high_rate_check(pairs))
    else:
        write_csv(output / "shifts.csv", rate_shifts(pairs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="paired T1 deployment directory")
    parser.add_argument(
        "--refined", action="store_true", help="score the three-rate joint deployment study"
    )
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="online-analysis-", dir=ROOT / "build"))
    print(output, flush=True)
    analyze(args.root, output, refined=args.refined)


if __name__ == "__main__":
    main()
