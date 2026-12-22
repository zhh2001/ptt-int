"""Tune predictive and depth triggers with and without a high-depth sampling floor."""

import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from statistics import fmean

import yaml

from analysis.budgets import candidates, sampler_config
from analysis.compare import write_csv
from analysis.frontier import CAPS, Point, frontier, weights
from analysis.rate_control import grid
from analysis.reconstruction import event_windows
from analysis.replay import (
    DEPTH_POLICIES,
    Policy,
    Sampler,
    level_policy,
    load_trace,
    online_policy,
    rate_threshold,
    replay,
)
from experiments.epochs import normalized_config
from experiments.shapes import CALIBRATION
from experiments.transfer import RATES

FAMILIES = ("gated", "floor", "ratelevel", "ratefloor")
SEEDS = tuple(range(171, 179))


def options(cfg):
    for p in candidates(cfg):
        if p.name == "gated":
            yield p
            yield Policy("floor", p.args)
    for p in grid(cfg):
        yield p
        yield Policy("ratefloor", p.args)


def port_score(points, sampler, windows=None):
    """Cache emissions and reconstruct from reports, independent of sampler registers."""
    emitted = bytearray(len(points))
    errors = []
    last = None
    for i, point in enumerate(points):
        emitted[i] = sampler.step(point)
        if windows:
            if emitted[i]:
                last = point.qdepth
            if last is None:
                raise ValueError("missing initial queue report")
            errors.append(abs(point.qdepth - last))
    mae = {
        ms: fmean(fmean(errors[i] for i in window) for window in events)
        for ms, events in (windows or {}).items()
    }
    return int.from_bytes(emitted, "little"), mae


def tune_scores(trace, cfg, rate, policies):
    """Score the original 50 ms objective."""
    for label, losses, cost in window_scores(trace, cfg, rate, policies, (50,)):
        yield label, losses[50], cost


def window_scores(trace, cfg, rate, policies, windows_ms):
    """Reuse identical local policies across combinations of upstream and bottleneck settings."""
    for policy, (first, _), (second, mae) in port_pairs(
        trace, cfg, rate, policies, windows_ms, port_score
    ):
        yield policy.label, mae, link_cost(first, second, trace.original_bytes)


def link_cost(first, second, original_bytes):
    # An upstream record traverses both links. Two records share the second shim.
    extra = 40 * first.bit_count() + 20 * second.bit_count() - 8 * (first & second).bit_count()
    return 100 * extra / original_bytes


def port_pairs(trace, cfg, rate, policies, windows_ms, score):
    """Score each effective local trigger once, then pair the results across the two ports."""
    windows = {ms: [] for ms in windows_ms}
    for _, ms, window in event_windows(
        trace.bottleneck, cfg["queue"], windows_ms, include_same_us=True
    ):
        windows[ms].append([p.port_seq - 1 for p, _ in window])
    peak = max(p.qdepth for p in trace.upstream)
    upstream, downstream = {}, {}
    local = normalized_config(cfg, rate)
    for p in policies:
        if p.name == "hybrid":
            near, depth, quiet, watch, fall, rule = p.args
            effective = rate_threshold(
                depth,
                rule,
                cfg["queue"]["event_threshold_packets"],
                cfg["predictor"]["epoch_us"],
                local["port_epoch"]["epoch_us"],
            )
            a = Policy("hybrid", (near, min(depth, peak + 1), quiet, watch, fall, "depth"))
            b = Policy("hybrid", (near, effective, quiet, watch, fall, "depth"))
            setting = sampler_config(cfg, rate, p)
        elif p.name in DEPTH_POLICIES:
            a, b = level_policy(p, local, (1, 2)), level_policy(p, local, (2, 2))
            # Thresholds above all upstream observations cannot be reached.
            a = Policy(
                a.name, (min(a.args[0], peak + 1), min(a.args[1], peak + 1), *a.args[2:])
            )
            setting = local
        else:
            a = b = p
            setting = sampler_config(cfg, rate, p)
        if a not in upstream:
            upstream[a] = score(trace.upstream, Sampler(a, setting, port=(1, 2)))
        if b not in downstream:
            downstream[b] = score(trace.bottleneck, Sampler(b, setting, port=(2, 2)), windows)
        yield p, upstream[a], downstream[b]


def tune_trace(source, rate, seed, grid_factory=options):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    folder = source / str(rate)
    deployed = yaml.safe_load((folder / "config.yaml").read_text())
    trace = load_trace(folder / f"calibrate-{seed}")
    replay(trace, online_policy(deployed), deployed, verify=True)
    scores = list(tune_scores(trace, cfg, rate, grid_factory(cfg)))
    print(f"{rate} seed {seed}: {len(scores)} policies", flush=True)
    return scores


def tune(source, root, workers=9, *, seeds=CALIBRATION, grid_factory=options):
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (rate, seed): pool.submit(tune_trace, source, rate, seed, grid_factory)
            for rate in RATES
            for seed in seeds
        }
        for rate in RATES:
            for scores in zip(*(jobs[rate, seed].result() for seed in seeds), strict=True):
                rows.append(
                    {
                        "service_pps": rate,
                        "policy": scores[0][0],
                        "mae": fmean(s[1] for s in scores),
                        "cost": fmean(s[2] for s in scores),
                    }
                )
    write_csv(root / "tuning.csv", rows)


def tuning_points(root):
    by_rate = defaultdict(list)
    with (root / "tuning.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            label = r["policy"]
            by_rate[int(r["service_pps"]), label.split("-")[0]].append(
                Point(float(r["cost"]), float(r["mae"]), label)
            )
    return by_rate


def hulls(root):
    return {key: frontier(points) for key, points in tuning_points(root).items()}


def load_plans(root, cfg, filename="plans.csv", *, grid_factory=options):
    labels = {p.label: p for p in grid_factory(cfg)}
    by_rate = defaultdict(lambda: defaultdict(dict))
    with (root / filename).open(newline="") as stream:
        for r in csv.DictReader(stream):
            p = labels[r["policy"]]
            by_rate[int(r["service_pps"])][r["plan"], p.name][p] = float(r["probability"])
    return {rate: dict(plans) for rate, plans in by_rate.items()}


def selections(curves):
    common = min(curve[-1].cost for curve in curves.values())
    for name, curve in curves.items():
        for cap in CAPS:
            target = min(cap, curve[-1].cost)
            yield f"cap-{cap}", name, target, weights(curve, target)
        yield "common", name, common, weights(curve, common)


def freeze(root):
    curves = hulls(root)
    rows = []
    for rate in RATES:
        local = {name: curves[rate, name] for name in FAMILIES}
        for plan, name, target, pair in selections(local):
            for point, w in pair:
                rows.append(
                    {
                        "service_pps": rate,
                        "plan": plan,
                        "family": name,
                        "target_pct": target,
                        "policy": point.label,
                        "probability": w,
                        "tune_cost": point.cost,
                        "tune_mae": point.mae,
                    }
                )
    write_csv(root / "plans.csv", rows)
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    # The first endpoint is always within the cap, even for a two-point plan.
    return {rate: next(iter(plans[rate]["cap-1.0", "floor"])) for rate in RATES}
