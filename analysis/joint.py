"""Choose whole-run mixtures and individual settings for two reconstruction queries."""

import argparse
import csv
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

from analysis.baselines import WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.frontier import FAMILIES, Point, frontier, weights
from analysis.generalization import average, collect, pooled
from analysis.replay import online_policy
from analysis.window_tuning import CAP, LOOKBACKS, candidates, objectives
from control.generate_p4_params import ROOT
from experiments.transfer import RATES

SHARES = tuple(range(0, 101, 10))
SEEDS = {
    "holds": tuple(range(291, 299)),
    "fanin": tuple(range(301, 309)),
    "batches": tuple(range(311, 319)),
}


def loss(long, short, share):
    """Expected MAE when share percent of queries ask for the last 10 ms."""
    if share in (0, 100):
        return short if share else long
    return ((100 - share) * long + share * short) / 100


def query_points(points, share):
    """Pair tuning losses for a single reporting schedule across both queries."""
    combined = []
    for a, b in zip(points[50], points[10], strict=True):
        if a.label != b.label or a.cost != b.cost:
            raise ValueError("the two queries must use the same reports")
        combined.append(Point(a.cost, loss(a.mae, b.mae, share), a.label))
    return combined


def choices(points, target, share):
    """Use the same tuning cost target for every query mix within a condition."""
    combined = query_points(points, share)
    curve = frontier(combined)
    best = min((p for p in combined if p.cost <= CAP), key=lambda p: (p.mae, p.cost, p.label))
    matched = curve
    if target > curve[-1].cost and curve[-1].mae == 0:
        # Match the target on the zero-error plateau. Capped choices stop at its start.
        zero = {}
        for p in sorted(combined, key=lambda p: (p.cost, p.label)):
            if p.mae == 0:
                zero.setdefault(p.cost, p)
        matched = list(zero.values())
    yield "matched", target, weights(matched, target)
    yield "cap", CAP, weights(curve, min(CAP, curve[-1].cost))
    yield "single", CAP, [(best, 1.0)]


def selections(scores, *, rates=RATES, shares=SHARES):
    for rate in rates:
        # Preserve the comparison budget from the 50, 25 and 10 ms searches.
        target = min(
            CAP,
            *(frontier(scores[rate, ms, f])[-1].cost for ms in LOOKBACKS for f in FAMILIES),
        )
        for family in FAMILIES:
            yield from plan_rows(scores, rate, family, target, shares)


def plan_rows(scores, rate, family, target, shares):
    """Select each query mix using the supplied common cost for this condition."""
    points = {ms: scores[rate, ms, family] for ms in (50, 10)}
    for share in shares:
        for mode, budget, pair in choices(points, target, share):
            for vertex, probability in pair:
                yield {
                    "service_pps": rate,
                    "plan": f"{mode}-{share}",
                    "family": family,
                    "budget": budget,
                    "policy": vertex.label,
                    "probability": probability,
                    "tune_cost": vertex.cost,
                    "tune_mae": vertex.mae,
                }


def freeze(source, root):
    for workload in WORKLOADS:
        folder = root / workload
        folder.mkdir()
        write_csv(folder / "plans.csv", selections(objectives(source / workload)))


def score_queries(rows):
    """Compare one frozen history to separately tuned histories on the same events."""
    index = {(r["plan"], r["family"], r["service_pps"], r["seed"], r["kind"]): r for r in rows}
    for (plan, *cell), row in index.items():
        mode, share = plan.split("-")
        long = index[(f"{mode}-0", *cell)]["mae50"]
        short = index[(f"{mode}-100", *cell)]["mae10"]
        row["joint"] = loss(row["mae50"], row["mae10"], int(share))
        row["separate"] = loss(long, short, int(share))
        row["extra"] = row["joint"] - row["separate"]


def assignments(root):
    groups = defaultdict(list)
    with (root / "schedule.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            groups[row["workload"], int(row["service_pps"]), row["family"]].append(
                int(row["seed"])
            )
    for workload, seeds in SEEDS.items():
        for rate in RATES:
            if sorted(s for f in FAMILIES for s in groups[workload, rate, f]) != list(seeds):
                raise ValueError(f"incomplete schedule for {workload} at {rate}")
    return groups


def score_group(folder, rate, family, seeds, plans, kinds, source=None):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    location = (source or folder) / str(rate) / family
    online = online_policy(yaml.safe_load((location / "config.yaml").read_text()))
    if plans["single-50", family] != {online: 1.0}:
        raise ValueError(f"expected the equal-weight single setting in {location}")
    for seed in seeds:
        if not (location / f"test-{seed}" / "complete").is_file():
            raise ValueError(f"missing run in {location} for seed {seed}")
    if source is not None:
        (folder / str(rate) / family).mkdir(exist_ok=True, parents=True)
    return collect(folder, rate, cfg, plans, sorted(seeds), kinds, source, deployment=family)


def with_share(rows):
    for row in rows:
        yield dict(short_query_pct=int(row["plan"].split("-")[1]), **row)


def by_workload(scores):
    groups = defaultdict(list)
    for workload, rows in scores.items():
        for row in rows:
            groups[workload, row["service_pps"], row["plan"], row["family"]].append(row)
    for (workload, rate, plan, family), values in groups.items():
        yield dict(
            workload=workload,
            service_pps=rate,
            plan=plan,
            family=family,
            events=sum(r["events"] for r in values),
            **average(values),
        )


def evaluate(root, workers, *, source=None, grid_factory=candidates):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    groups = assignments(source or root)
    jobs = defaultdict(list)
    scores = {}
    with ProcessPoolExecutor(workers) as pool:
        for workload, (_, _, kinds) in WORKLOADS.items():
            folder = root / workload
            plans = load_plans(folder, cfg, grid_factory=grid_factory)
            for rate in RATES:
                for family in FAMILIES:
                    seeds = groups[workload, rate, family]
                    jobs[workload].append(
                        pool.submit(
                            score_group,
                            folder,
                            rate,
                            family,
                            seeds,
                            plans[rate],
                            kinds,
                            source / workload if source else None,
                        )
                    )
        for name, tasks in jobs.items():
            rows = [r for task in tasks for r in task.result()]
            score_queries(rows)
            rows.extend(list(pooled(rows)))
            write_csv(root / name / "seeds.csv", with_share(rows))
            scores[name] = rows
    write_csv(root / "conditions.csv", with_share(by_workload(scores)))
    means, gaps = aggregate(
        scores, test_seeds=SEEDS, extra_metrics=["mae10", "joint", "separate", "extra"]
    )
    write_csv(root / "summary.csv", with_share(means))
    write_csv(root / "differences.csv", with_share(gaps))
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    evaluate(args.directory, args.workers)


if __name__ == "__main__":
    main()
