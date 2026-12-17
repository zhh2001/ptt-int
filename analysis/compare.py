"""Tune on separate T1 runs and compare frozen policies on paired test traces."""

import argparse
import csv
import random
from collections import defaultdict
from pathlib import Path
from statistics import fmean, stdev
from typing import NamedTuple

import yaml

from analysis.reconstruction import (
    event_windows,
    reconstruction_errors,
    score,
    summarize,
)
from analysis.replay import Policy, candidates, load_trace, online_policy, replay
from experiments.workload import (
    CHANGE_TEST_SEEDS,
    CHANGE_TUNE_SEEDS,
    TEST_SEEDS,
    TUNE_SEEDS,
)

# Percent of original IPv4 bytes across both monitored transmissions.
BUDGETS = (0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.5, 2.0)
CHANGE_BUDGETS = tuple(sorted(set(BUDGETS) | {i / 100 for i in range(80, 101, 2)}))
FAMILIES = ("ptt", "fixed", "periodic", "delta")
ABLATIONS = (
    "asym",
    "levelasym",
    "binaryasym",
    "earlyasym",
    "directional",
    "adaptive",
    "level",
    "binary",
    "early",
)


class Result(NamedTuple):
    seed: int
    policy: Policy
    window_ms: int
    original_bytes: int
    extra_bytes: int
    events: int
    scored: int
    coverage: float | None
    mae: float | None
    slow: float | None
    fast: float | None
    all_mae: float | None = None
    falling_mae: float | None = None
    noncrossing_bytes: int | None = None

    @property
    def cost(self):
        return 100 * self.extra_bytes / self.original_bytes


def mean(values):
    defined = [x for x in values if x is not None]
    return fmean(defined) if defined else None


class Timing(NamedTuple):
    status: str
    lead_us: int | None = None
    sample_lead_us: int | None = None
    sample_seq: int | None = None


def timing(run, index, level, queue):
    """Match the active spell or the first late spell before release."""
    points, states = run.points, run.states
    release = queue["release_threshold_packets"]
    start = index
    if states[index] >= level:
        while start and states[start - 1] >= level:
            start -= 1
        # A spell starting before the previous episode released cannot be reused.
        for j in range(index - 1, -1, -1):
            if j <= start and points[j].qdepth < release:
                break
            if points[j].qdepth >= queue["event_threshold_packets"]:
                return Timing("retained")
    else:
        while start < len(points) and points[start].qdepth >= release:
            if states[start] >= level:
                break
            start += 1
        else:
            return Timing("absent")

    def lead(i):
        diff = points[index].egress_ts_us - points[i].egress_ts_us
        return (diff + (1 << 47)) % (1 << 48) - (1 << 47)

    for i in range(start, len(points)):
        if states[i] < level or (i > index and points[i].qdepth < release):
            break
        if points[i].sample is not None:
            return Timing("new", lead(start), lead(i), points[i].port_seq)
    return Timing("new", lead(start))


def drawdown(window):
    """Measure departures below a previous high within this event window."""
    peak = largest = below = errors = 0
    for point, error in window:
        peak = max(peak, point.qdepth)
        if point.qdepth < peak:
            largest = max(largest, peak - point.qdepth)
            below += 1
            if error is not None:
                errors += error
    return {"max_drawdown": largest, "below_peak_points": below, "below_peak_error_sum": errors}


def evaluate(
    directory,
    seed,
    policies,
    cfg,
    windows,
    same_us,
    *,
    details=None,
    deployed_cfg=None,
    config_for=None,
):
    """Reuse the trace and queue definition across candidate sampler configurations."""
    trace = load_trace(directory)
    with (directory / "trains.csv").open(newline="") as stream:
        trains = list(csv.DictReader(stream))
    labels = [t["kind"] for t in trains for _ in range(int(t["count"]))]
    if len(labels) != len(trace.bottleneck):
        raise ValueError(f"{directory}: train sizes do not match trace")
    # Counterfactual settings share the trace but can change the deployed policy's records.
    deployed = cfg if deployed_cfg is None else deployed_cfg
    default = online_policy(deployed)
    for policy in policies:
        sampler = cfg if config_for is None else config_for(policy)
        run = replay(trace, policy, sampler, verify=policy == default and sampler == deployed)
        by_window = defaultdict(list)
        for event, ms, window in event_windows(
            run.points, cfg["queue"], windows, include_same_us=same_us == "include"
        ):
            metrics = score([error for _, error in window], cfg["queue"]["capacity_packets"])
            index = event.port_seq - 1
            kind = labels[index]
            by_window[ms].append((kind, metrics))
            if details is not None:
                elevated = timing(run, index, 1, cfg["queue"])
                burst = timing(run, index, 2, cfg["queue"])
                before = None
                if elevated.sample_seq is not None:
                    before = sum(
                        err
                        for p, err in window
                        if p.port_seq < elevated.sample_seq and err is not None
                    )
                sample_states = [
                    run.states[p.port_seq - 1] for p, _ in window if p.sample is not None
                ]
                high_errors = [
                    err for p, err in window
                    if p.qdepth >= cfg["queue"]["release_threshold_packets"] and err is not None
                ]
                details["events"].append(
                    dict(
                        seed=seed,
                        policy=policy.label,
                        kind=kind,
                        seq=event.port_seq,
                        crossing_us=event.egress_ts_us,
                        window_ms=ms,
                        elevated=elevated.status,
                        elevated_lead_us=elevated.lead_us,
                        elevated_sample_lead_us=elevated.sample_lead_us,
                        burst=burst.status,
                        burst_lead_us=burst.lead_us,
                        burst_sample_lead_us=burst.sample_lead_us,
                        samples=len(sample_states),
                        watch_samples=sample_states.count(1),
                        burst_samples=sample_states.count(2),
                        absolute_error_sum=sum(err for _, err in window if err is not None),
                        high_depth_points=len(high_errors),
                        high_depth_error_sum=sum(high_errors),
                        high_depth_max_error=max(high_errors, default=None),
                        error_before_elevated_sample=before,
                        **drawdown(window),
                        **metrics._asdict(),
                    )
                )
        all_mae = falling_mae = noncrossing_bytes = None
        if details is not None:
            errors = [err for _, _, err in reconstruction_errors(run.points, cfg["queue"])]
            all_mae = mean(errors)
            falling_mae = mean(
                errors[i]
                for i in range(1, len(errors))
                if run.points[i].qdepth < run.points[i - 1].qdepth
            )
            noncrossing_bytes = 0
            for train in trains:
                lo = int(train["first_seq"]) - 1
                hi = lo + int(train["count"])
                peaks = max(p.qdepth for p in run.points[lo:hi])
                if peaks < cfg["queue"]["event_threshold_packets"]:
                    noncrossing_bytes += sum(run.extra_bytes[lo:hi])
                starts = sum(
                    run.states[i] == 2 and (i == 0 or run.states[i - 1] != 2) for i in range(lo, hi)
                )
                details["trains"].append(
                    dict(
                        seed=seed,
                        policy=policy.label,
                        **train,
                        peak=peaks,
                        extra_bytes=sum(run.extra_bytes[lo:hi]),
                        burst_starts=starts,
                        burst_packets=run.states[lo:hi].count(2),
                    )
                )
        for ms in windows:
            rows = by_window[ms]
            count, stats = summarize([m for _, m in rows])
            yield Result(
                seed,
                policy,
                ms,
                trace.original_bytes,
                sum(run.extra_bytes),
                len(rows),
                count,
                stats.coverage,
                stats.mae_packets,
                mean(m.mae_packets for kind, m in rows if kind == "slow"),
                mean(m.mae_packets for kind, m in rows if kind == "fast"),
                all_mae,
                falling_mae,
                noncrossing_bytes,
            )


def tune(results, primary_ms, budgets=BUDGETS, families=FAMILIES):
    """Minimize mean run MAE under a common mean cost cap on tuning seeds only."""
    groups = defaultdict(list)
    for result in results:
        if result.window_ms == primary_ms:
            groups[result.policy].append(result)
    choices = defaultdict(list)
    for policy, rows in groups.items():
        mae = mean(r.mae for r in rows)
        if mae is not None:
            choices[policy.name].append((mae, fmean(r.cost for r in rows), policy))
    selected = {}
    for cap in budgets:
        for family in families:
            eligible = [x for x in choices[family] if x[1] <= cap]
            if eligible:
                selected[cap, family] = min(eligible)[2]
    return selected


def matched_variants(anchor):
    """Hold the 1% tuning winner's horizons and remaining limits fixed."""
    if anchor is None:
        return []
    near, far, quiet, watch, fall = anchor.args
    return [
        anchor,
        Policy("adaptive", (near, far, quiet, watch)),
        Policy("binaryasym", (near, far, quiet, quiet, fall)),
        Policy("earlyasym", (near, far, quiet, 1, fall)),
        Policy("directional", (quiet, fall)),
        Policy("delta", (quiet,)),
        Policy("ptt", (near, far)),
    ]


def paired_interval(rows, reference):
    """Percentile interval for baseline minus PTT, resampling whole seed pairs."""
    base = {r.seed: r.mae for r in reference if r.mae is not None}
    diffs = [r.mae - base[r.seed] for r in rows if r.mae is not None and r.seed in base]
    return bootstrap_interval(diffs)


def bootstrap_interval(diffs):
    """Resample one paired difference per independent seed."""
    if len(diffs) < 2:
        return len(diffs), mean(diffs), None, None
    rng = random.Random(2027)
    draws = sorted(fmean(rng.choices(diffs, k=len(diffs))) for _ in range(5000))
    return len(diffs), fmean(diffs), draws[125], draws[-126]


def report(results, selected, windows, default, same_us, families=FAMILIES, *, matched=()):
    groups = defaultdict(list)
    for row in results:
        groups[row.window_ms, row.policy].append(row)
    for ms in windows:
        caps = (None,) if matched else (*sorted({cap for cap, _ in selected}), None)
        for cap in caps:
            if matched:
                choices = matched
            elif cap is None and default is None:
                continue
            elif cap is None:
                choices = [default, Policy("reactive"), Policy("full")]
            else:
                choices = [selected.get((cap, family)) for family in families]
            for policy in choices:
                if policy is None:
                    continue
                rows = groups[ms, policy]
                maes = [r.mae for r in rows if r.mae is not None]
                ref = groups[ms, choices[0]] if choices[0] and policy != choices[0] else []
                n, diff, lower, upper = paired_interval(rows, ref)
                yield {
                    "primary_ms": windows[0],
                    "window_ms": ms,
                    "same_us": same_us,
                    "budget_pct": cap,
                    "policy": policy.label,
                    "runs": len(rows),
                    "scored_runs": len(maes),
                    "events": sum(r.events for r in rows),
                    "scored_events": sum(r.scored for r in rows),
                    "overhead_pct": fmean(r.cost for r in rows),
                    "mae_packets": mean(maes),
                    "sd_packets": stdev(maes) if len(maes) > 1 else None,
                    "slow_mae": mean(r.slow for r in rows),
                    "fast_mae": mean(r.fast for r in rows),
                    "all_mae": mean(r.all_mae for r in rows),
                    "falling_mae": mean(r.falling_mae for r in rows),
                    "noncrossing_bytes": mean(r.noncrossing_bytes for r in rows),
                    "pairs": n,
                    "reference": choices[0].label if choices[0] else None,
                    "diff_vs_ptt": diff,
                    "lo95": lower,
                    "hi95": upper,
                }


def write_csv(path, rows):
    with path.open("w", newline="") as stream:
        writer = None
        for row in rows:
            if writer is None:
                writer = csv.DictWriter(stream, fieldnames=row.keys())
                writer.writeheader()
            writer.writerow(row)


def compare(root, windows, same_us):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    default = online_policy(cfg)
    if "change" in cfg:
        families = ABLATIONS + FAMILIES
        tune_seeds, test_seeds = CHANGE_TUNE_SEEDS, CHANGE_TEST_SEEDS
    else:
        families = FAMILIES
        tune_seeds, test_seeds = TUNE_SEEDS, TEST_SEEDS
    policies = sorted(set(candidates(cfg)) | {default})
    tuning = []
    for seed in tune_seeds:
        print(f"Tuning on seed {seed} with {len(policies)} configurations", flush=True)
        tuning.extend(evaluate(root / f"tune-{seed}", seed, policies, cfg, windows, same_us))
    caps = CHANGE_BUDGETS if "change" in cfg else BUDGETS
    selected = tune(tuning, windows[0], budgets=caps, families=families)
    write_results(root / "tuning.csv", tuning, same_us)
    evaluate_frozen(root, cfg, selected, test_seeds, windows, same_us, families, default)


def write_results(path, results, same_us):
    write_csv(
        path,
        (
            dict(r._asdict(), policy=r.policy.label, overhead_pct=r.cost, same_us=same_us)
            for r in results
        ),
    )


def evaluate_frozen(root, cfg, selected, test_seeds, windows, same_us, families, default=None):
    """Score frozen settings and fixed-parameter variants on the same test runs."""
    matched = matched_variants(selected.get((1.0, "asym")))
    frozen = set(selected.values()) | set(matched)
    if default is not None:
        frozen.update((default, Policy("reactive"), Policy("full")))
    frozen = sorted(frozen)
    tested = []
    details = defaultdict(list)
    for seed in test_seeds:
        print(f"Testing seed {seed} with {len(frozen)} frozen configurations", flush=True)
        tested.extend(
            evaluate(root / f"test-{seed}", seed, frozen, cfg, windows, same_us, details=details)
        )
    write_results(root / "heldout.csv", tested, same_us)
    for name in ("events", "trains"):
        write_csv(root / f"{name}.csv", details[name])
    write_csv(
        root / "comparison.csv", report(tested, selected, windows, default, same_us, families)
    )
    if matched:
        write_csv(
            root / "matched.csv",
            report(tested, selected, windows, default, same_us, matched=matched),
        )
    print(root / "comparison.csv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--window-ms",
        type=int,
        nargs="+",
        default=[50, 10, 25],
        help="the first window sets the tuning objective",
    )
    parser.add_argument("--same-us", choices=("include", "exclude"), default="include")
    args = parser.parse_args()
    if min(args.window_ms) <= 0 or len(set(args.window_ms)) != len(args.window_ms):
        parser.error("window lengths must be distinct positive integers")
    compare(args.root, args.window_ms, args.same_us)


if __name__ == "__main__":
    main()
