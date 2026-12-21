"""Refine queue change limits while retaining the two original trigger grids."""

import argparse
import csv
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.baselines import BUDGETS, WORKLOADS
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.discreteness import replay_plans
from analysis.floor import link_cost, load_plans, port_pairs
from analysis.frontier import FAMILIES, Point, frontier, weights
from analysis.joint import loss
from analysis.model import CLOCK_MASK
from analysis.replay import Policy, load_trace, online_policy
from analysis.window_tuning import candidates
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.transfer import RATES


def first_stage(quiet, watch, fall):
    """Return the first of the nested searches that admits these limits."""
    if fall != 8:
        return "full"
    if watch != 2:
        return "watch"
    return "quiet" if quiet in (5, 7) else "base"


STAGES = ("base", "quiet", "watch", "full")
LIMITS = tuple((q, w, f) for q in range(3, 9) for w in (1, 2, 3) for f in range(q, 9))


def triggers(cfg):
    return (p for p in candidates(cfg) if p.args[2:5] == (3, 2, 8))


def variants(trigger):
    for limits in LIMITS:
        yield Policy(trigger.name, (*trigger.args[:2], *limits, *trigger.args[5:]))


def grid(cfg):
    for trigger in triggers(cfg):
        yield from variants(trigger)


def sweep(points, sampler, windows=None):
    """Share the port state trace across limits. Reports never feed back into transitions."""
    release = sampler.cfg["queue"]["release_threshold_packets"]
    silence = sampler.cfg["freshness"]["max_silence_us"]
    states = []
    for p in points:
        sampler.step(p)
        states.append((p.qdepth, p.egress_ts_us, sampler.port.state))
    scores = []
    for quiet, watch, fall in LIMITS:
        rising = (quiet, watch, 1)
        # One bit per departure for link accounting. The first packet always reports.
        mask = bytearray((len(states) + 7) // 8)
        errors = []
        last, timestamp = states[0][:2]
        for i, (q, now, state) in enumerate(states):
            delta = q - last
            limit = fall if delta < 0 and q < release else rising[state]
            if i == 0 or abs(delta) >= limit or ((now - timestamp) & CLOCK_MASK) >= silence:
                mask[i // 8] |= 1 << (i % 8)
                last, timestamp = q, now
            if windows:
                errors.append(abs(q - last))
        losses = {
            ms: fmean(fmean(errors[i] for i in ix) for ix in group)
            for ms, group in (windows or {}).items()
        }
        scores.append((int.from_bytes(mask, "little"), losses))
    return scores


def run_scores(trace, cfg, rate, policies):
    for _, up, down in port_pairs(trace, cfg, rate, policies, (50, 10), sweep):
        for (a, _), (b, mae) in zip(up, down, strict=True):
            yield link_cost(a, b, trace.original_bytes), mae[50], mae[10]


def tune_cell(source, folder, workload, rate):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    runs = []
    for seed in WORKLOADS[workload][0]:
        trace = load_trace(source / str(rate) / f"calibrate-{seed}")
        runs.append(list(run_scores(trace, cfg, rate, triggers(cfg))))
        print(f"{workload} {rate} seed {seed}: {len(runs[-1])} settings", flush=True)

    def rows():
        for policy, *values in zip(grid(cfg), *runs, strict=True):
            cost, long, short = map(fmean, zip(*values, strict=True))
            yield dict(
                policy=policy.label,
                stage=first_stage(*policy.args[2:5]),
                cost=cost,
                mae50=long,
                mae10=short,
            )

    write_csv(folder / f"tuning-{rate}.csv", rows())
    return list(freeze_cell(folder, rate))


def selections(points, budgets=BUDGETS):
    hull = frontier(points)
    for budget in budgets:
        best = min(
            (p for p in points if p.cost <= budget), key=lambda p: (p.mae, p.cost, p.label)
        )
        yield f"single-{budget:.2f}", [(best, 1.0)]
        yield f"cap-{budget:.2f}", weights(hull, min(budget, hull[-1].cost))


def freeze_cell(folder, rate):
    additions = defaultdict(list)
    with (folder / f"tuning-{rate}.csv").open(newline="") as stream:
        for r in csv.DictReader(stream):
            label = r["policy"]
            point = Point(
                float(r["cost"]), loss(float(r["mae50"]), float(r["mae10"]), 50), label
            )
            additions[r["stage"], label.split("-")[0]].append(point)
    for family in FAMILIES:
        points = []
        for stage in STAGES:
            points.extend(additions[stage, family])
            for plan, pair in selections(points):
                for p, prob in pair:
                    yield dict(
                        service_pps=rate,
                        plan=f"{stage}-{plan}",
                        family=family,
                        policy=p.label,
                        probability=prob,
                        tune_cost=p.cost,
                        tune_mae=p.mae,
                    )


def tune(sources, root, workers):
    with ProcessPoolExecutor(workers) as pool:
        jobs = {}
        for workload, source in sources.items():
            folder = root / workload
            folder.mkdir()
            jobs[workload] = [
                pool.submit(tune_cell, source, folder, workload, rate) for rate in RATES
            ]
        for name, tasks in jobs.items():
            write_csv(
                root / name / "plans.csv", (row for task in tasks for row in task.result())
            )


def effects(estimates):
    """Compute paired changes from the original to the full grid on the same trace."""
    for family in FAMILIES:
        for mode in ("single", "cap"):
            name = f"{mode}-1.00"
            before, after = (estimates[f"{stage}-{name}", family] for stage in ("base", "full"))
            yield (f"change-{name}", family), {k: after[k] - before[k] for k in before}


def compile_main(root):
    """Compile the 18 single settings selected at the primary cap."""
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    for workload in WORKLOADS:
        folder = root / workload
        plans = load_plans(folder, cfg, grid_factory=grid)
        for rate in RATES:
            for family in FAMILIES:
                [policy] = plans[rate]["full-single-1.00", family]
                selected = sampler_config(cfg, rate, policy)
                if online_policy(selected) != policy:
                    raise ValueError(f"configuration mismatch for {policy.label}")
                target = folder / str(rate) / family
                target.mkdir(parents=True, exist_ok=True)
                (target / "config.yaml").write_text(yaml.safe_dump(selected, sort_keys=False))
                build(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for workload in WORKLOADS:
        parser.add_argument(
            f"--{workload}", type=Path, required=True, help="calibration directory"
        )
    parser.add_argument("--runs", type=Path, required=True, help="joint experiment directory")
    parser.add_argument("--workers", type=int, default=9)
    parser.add_argument(
        "--compile", action="store_true", help="build the primary single settings"
    )
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="refinement-", dir=ROOT / "build"))
    print(root, flush=True)
    tune({name: getattr(args, name) for name in WORKLOADS}, root, args.workers)
    if args.compile:
        compile_main(root)
    replay_plans(root, args.runs, args.workers, grid, effects)


if __name__ == "__main__":
    main()
