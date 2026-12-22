"""Select common and rate-specific samplers under per-rate byte caps."""

import argparse
import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean

import yaml

from analysis.compare import evaluate, paired_interval, report, write_csv
from analysis.epochs import FAMILIES
from analysis.recovery import BUDGETS, grid, seed_means
from analysis.replay import Policy, load_trace, online_policy, replay
from analysis.transfer import windows_for
from experiments.confirm import WINDOWS
from experiments.epochs import normalized_config
from experiments.transfer import MIXES, RATES
from experiments.workload import SERVICE_PPS

TUNE_SEEDS = (121, 122, 123)
TEST_SEEDS = tuple(range(131, 139))


def candidates(cfg):
    return sorted((p for p in grid(cfg) if p.name in FAMILIES), key=lambda p: p.name)


def sampler_config(cfg, rate, policy):
    """Preserve the nominal far span at the reference rate as a lower bound."""
    local = normalized_config(cfg, rate)
    if policy.name in ("ratelevel", "instant"):
        watch, burst, quiet, rise, fall, w_rule, b_rule = policy.args
        local["watch_depth"] = {"packets": watch, "rule": w_rule}
        local["burst_depth"] = {"packets": burst, "rule": b_rule}
        local["change"] = {"quiet_packets": quiet, "watch_packets": rise, "low_fall_packets": fall}
        if policy.name == "instant":
            local["change"]["per_departure"] = True
    if policy.name in ("gated", "floor", "hybrid", "fast", "prompt"):
        local.pop("watch_depth", None)
        local.pop("burst_depth", None)
        if policy.name == "hybrid":
            near, depth, quiet, watch, fall, rule = policy.args
            far = cfg["predictor"]["far_horizon"]
            local["watch_depth"] = {"packets": depth, "rule": rule}
        else:
            near, far, quiet, watch, fall = policy.args
        local["predictor"] = dict(cfg["predictor"], near_horizon=near, far_horizon=far)
        local["change"] = {"quiet_packets": quiet, "watch_packets": watch, "low_fall_packets": fall}
        if policy.name == "floor":
            local["change"]["watch_at_release"] = True
        if policy.name == "prompt":
            local["change"]["immediate_recovery"] = True
        if policy.name == "fast":
            local["change"]["fast_watch"] = True
        local["port_epoch"].update(near_horizon=near, far_horizon=far * max(1, rate // SERVICE_PPS))
    return local


def score_run(run, cfg, rate, seed, policies, windows, *, deployed, details=None):
    """Apply each candidate's own far span, independent of the deployed selection."""
    return evaluate(
        run,
        seed,
        policies,
        cfg,
        windows,
        "include",
        details=details,
        deployed_cfg=deployed,
        config_for=lambda policy: sampler_config(cfg, rate, policy),
    )


def tune_run(root, rate, mix, seed):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    folder = root / str(rate) / mix
    run = folder / f"tune-{seed}"
    replay(load_trace(run), online_policy(cfg), cfg, verify=True)
    rows = score_run(run, cfg, rate, seed, candidates(cfg), (50,), deployed=cfg)
    write_csv(
        folder / f"tuning-{seed}.csv",
        (dict(r._asdict(), policy=r.policy.label, overhead_pct=r.cost) for r in rows),
    )
    print(f"Scored {run}", flush=True)


def tuning_scores(root, seeds):
    """Pool bytes within a seed, then weight seeds and mixes equally for MAE."""
    scores = {}
    for rate in RATES:
        groups = defaultdict(list)
        for seed in seeds:
            within_seed = defaultdict(list)
            for mix in MIXES:
                path = root / str(rate) / mix / f"tuning-{seed}.csv"
                with path.open(newline="") as stream:
                    for row in csv.DictReader(stream):
                        within_seed[row["policy"]].append(row)
            for label, rows in within_seed.items():
                if len(rows) != len(MIXES) or not all(r["mae"] for r in rows):
                    raise ValueError(f"incomplete tuning scores for {rate}, {seed}, {label}")
                mae = fmean(float(r["mae"]) for r in rows)
                cost = (
                    100
                    * sum(int(r["extra_bytes"]) for r in rows)
                    / sum(int(r["original_bytes"]) for r in rows)
                )
                groups[label].append((mae, cost))
        for label, rows in groups.items():
            scores[rate, label] = (fmean(m for m, _ in rows), fmean(c for _, c in rows))
    return scores


def choose(scores, policies, rates, budgets=BUDGETS):
    """Minimize the mean MAE across rates subject to a separate cap at each rate."""
    groups = defaultdict(list)
    for p in policies:
        rows = [scores[rate, p.label] for rate in rates]
        groups[p.name].append((fmean(m for m, _ in rows), max(c for _, c in rows), p))
    selected = {}
    for cap in budgets:
        for family, options in groups.items():
            feasible = [row for row in options if row[1] <= cap]
            if feasible:
                selected[cap, family] = min(feasible)[2]
    return selected


def freeze(root, seeds):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    policies = candidates(cfg)
    scores = tuning_scores(root, seeds)
    write_csv(
        root / "tuning.csv",
        (
            {"service_pps": rate, "policy": label, "mae_packets": mae, "overhead_pct": cost}
            for (rate, label), (mae, cost) in scores.items()
        ),
    )
    shared = choose(scores, policies, RATES)
    selections = []
    for rate in RATES:
        local = choose(scores, policies, (rate,))
        for strategy, chosen in (("shared", shared), ("per_rate", local)):
            for cap in BUDGETS:
                for family in FAMILIES:
                    p = chosen.get((cap, family))
                    mae, cost = scores[rate, p.label] if p else (None, None)
                    selections.append(
                        {
                            "strategy": strategy,
                            "service_pps": rate,
                            "budget_pct": cap,
                            "family": family,
                            "policy": p.label if p else None,
                            "tune_mae": mae,
                            "tune_overhead_pct": cost,
                        }
                    )
    write_csv(root / "selection.csv", selections)
    if (1.0, "gated") not in shared:
        raise ValueError("no shared predictive selection fits the 1% cap")
    for rate in RATES:
        config = sampler_config(cfg, rate, shared[1.0, "gated"])
        (root / str(rate) / "config.yaml").write_text(yaml.safe_dump(config))
    return shared


def selections(root, cfg, rate, filename="selection.csv"):
    policies = {p.label: p for p in candidates(cfg)}
    plans = {"shared": {}, "per_rate": {}}
    with (root / filename).open(newline="") as stream:
        for row in csv.DictReader(stream):
            if int(row["service_pps"]) == rate and row["policy"]:
                key = float(row["budget_pct"]), row["family"]
                plans[row["strategy"]][key] = policies[row["policy"]]
    return plans


def compare_rate(root, rate):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = selections(root, cfg, rate)
    summary, pooled = evaluate_plans(root, rate, plans, TEST_SEEDS, FAMILIES, root / str(rate))
    return summary, pooled, plans


def evaluate_plans(root, rate, plans, seeds, families, output, *, detail_plans=("shared",)):
    """Score frozen plans on one rate without writing into the source trace directory."""
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    folder = root / str(rate)
    deployed = yaml.safe_load((folder / "config.yaml").read_text())
    if deployed != sampler_config(cfg, rate, plans["shared"][1.0, "gated"]):
        raise ValueError(f"{rate}: deployment differs from the frozen 1% predictive selection")
    policies = sorted({p for plan in plans.values() for p in plan.values()})
    primary = {
        p.label for name in detail_plans for (cap, _), p in plans[name].items() if cap == 1.0
    }
    windows = windows_for(rate)
    runs = []
    summary = []
    details = defaultdict(list)

    def summarize(mix, results):
        for strategy, selected in plans.items():
            for row in report(results, selected, windows, None, "include", families):
                summary.append(dict(service_pps=rate, mix=mix, strategy=strategy, **row))

    for mix in MIXES:
        tested = []
        log = defaultdict(list)
        for seed in seeds:
            run = folder / mix / f"test-{seed}"
            tested.extend(
                score_run(run, cfg, rate, seed, policies, windows, deployed=deployed, details=log)
            )
        for name, rows in log.items():
            details[name].extend(dict(mix=mix, **r) for r in rows if r["policy"] in primary)
        summarize(mix, tested)
        runs.extend(tested)
    pooled = list(seed_means(runs))
    summarize("pooled", pooled)
    output.mkdir(parents=True, exist_ok=True)
    for name, rows in details.items():
        write_csv(output / f"{name}.csv", rows)
    return summary, pooled


def parameter_cost(runs, plans, rate):
    """Positive MAE differences measure the penalty for sharing parameters."""
    by_policy = defaultdict(list)
    for row in runs:
        if row.window_ms == WINDOWS[0]:
            by_policy[row.policy].append(row)
    for key, p in plans["shared"].items():
        local = plans["per_rate"][key]
        shared, separate = by_policy[p], by_policy[local]
        n, diff, lower, upper = paired_interval(shared, separate)
        yield {
            "service_pps": rate,
            "budget_pct": key[0],
            "family": key[1],
            "shared": p.label,
            "per_rate": local.label,
            "pairs": n,
            "mae_shared_minus_per_rate": diff,
            "lo95": lower,
            "hi95": upper,
            "overhead_pp_shared_minus_per_rate": fmean(r.cost for r in shared)
            - fmean(r.cost for r in separate),
        }


def combine_rates(by_rate):
    """Keep complete seed groups together even when selected policies differ across rates."""
    summary = []
    penalties = []
    for cap in BUDGETS:
        plans = {"shared": {}, "per_rate": {}}
        combined = []
        for strategy, selected in plans.items():
            for family in FAMILIES:
                key = cap, family
                choices = {
                    rate: selections[strategy].get(key) for rate, (_, selections) in by_rate.items()
                }
                if not all(choices.values()):
                    continue
                # A rate-specific plan has one policy per rate, listed in selection.csv.
                label = choices[RATES[0]] if strategy == "shared" else Policy(family, ("per_rate",))
                selected[key] = label
                for rate, (rows, _) in by_rate.items():
                    combined.extend(
                        r._replace(policy=label)
                        for r in rows
                        if r.policy == choices[rate] and r.window_ms in WINDOWS
                    )
        pooled = list(seed_means(combined))
        penalties.extend(parameter_cost(pooled, plans, "all"))
        for strategy, selected in plans.items():
            for row in report(pooled, selected, WINDOWS, None, "include", FAMILIES):
                summary.append(dict(service_pps="all", mix="pooled", strategy=strategy, **row))
    return summary, penalties


def analyze(root):
    comparison = []
    penalty = []
    heldout = []
    by_rate = {}
    with ProcessPoolExecutor(max_workers=len(RATES)) as pool:
        jobs = {rate: pool.submit(compare_rate, root, rate) for rate in RATES}
        for rate, job in jobs.items():
            summary, pooled, plans = job.result()
            by_rate[rate] = pooled, plans
            comparison.extend(summary)
            penalty.extend(parameter_cost(pooled, plans, rate))
            for r in pooled:
                data = dict(r._asdict(), policy=r.policy.label, overhead_pct=r.cost)
                heldout.append(dict(service_pps=rate, **data))
    summary, effects = combine_rates(by_rate)
    comparison.extend(summary)
    penalty.extend(effects)
    write_csv(root / "heldout.csv", heldout)
    write_csv(root / "comparison.csv", comparison)
    write_csv(root / "sharing.csv", penalty)
    print(root / "comparison.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
