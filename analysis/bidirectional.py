"""Transfer frozen samplers between controlled queue trajectories and UDP fan-in."""

import argparse
import random
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

import yaml

from analysis.calibration import CALIBRATION, PAIRS
from analysis.calibration import SEEDS as HOLD_SEEDS
from analysis.compare import write_csv
from analysis.floor import FAMILIES, load_plans, tune, tuning_points
from analysis.frontier import Point, frontier, weights
from analysis.generalization import difference, estimates, evaluate_plans
from analysis.retune import SEEDS as FANIN_SEEDS
from control.generate_p4_params import ROOT
from experiments.fanin import KINDS
from experiments.generalization import PATTERNS
from experiments.transfer import RATES


def selections(source, target):
    """Use target costs alone to reorder and mix the source vertices."""
    original, calibrated, local = {}, {}, {}
    for family in source:
        original[family] = frontier(source[family])
        costs = {p.label: p.cost for p in target[family]}
        calibrated[family] = sorted(Point(costs[p.label], p.mae, p.label) for p in original[family])
        local[family] = frontier(target[family])

    curves = [*calibrated.values(), *local.values()]
    low = max(curve[0].cost for curve in curves)
    high = min(curve[-1].cost for curve in curves)
    if low > high:
        raise ValueError(f"no shared target cost range: {low} > {high}")
    budget = min(high, max(low, 1.0))
    for plan, families, cost in (
        ("transfer", original, 1.0),
        ("calibrated", calibrated, budget),
        ("local", local, budget),
    ):
        for family, curve in families.items():
            for point, prob in weights(curve, cost):
                yield {
                    "plan": plan,
                    "family": family,
                    "target_pct": cost,
                    "policy": point.label,
                    "probability": prob,
                    "selection_cost": point.cost,
                }


def freeze(root):
    grids = {name: tuning_points(root / name) for name in ("holds", "fanin")}
    for source, target in (("holds", "fanin"), ("fanin", "holds")):
        rows = []
        for rate in RATES:
            choices = selections(
                {f: grids[source][rate, f] for f in FAMILIES},
                {f: grids[target][rate, f] for f in FAMILIES},
            )
            rows.extend(dict(service_pps=rate, **r) for r in choices)
        write_csv(root / target / "plans.csv", rows)


def penalties(rows, seeds, *, families=FAMILIES, pairs=PAIRS[:2]):
    """Pair transfer and local estimates, then compare the penalties of the two triggers."""
    rng = random.Random(2027)
    draws = [rng.choices(range(len(seeds)), k=len(seeds)) for _ in range(5000)]
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for row in rows:
        groups[row["service_pps"]][row["plan"], row["family"]][row["kind"]].append(row)
    for rate, plans in groups.items():
        samples = {}
        for key, patterns in plans.items():
            for group in patterns.values():
                group.sort(key=lambda r: r["seed"])
                if tuple(r["seed"] for r in group) != seeds:
                    raise ValueError(f"incomplete pairing for {key} at {rate}")
            errors = estimates(patterns, draws)
            samples[key] = {
                "mae50": errors["mean"],
                "worst": errors["worst"],
                "cost": estimates(patterns, draws, "cost")["mean"],
            }
        for plan in ("transfer", "calibrated"):
            for metric in ("mae50", "worst", "cost"):
                keys = {"service_pps": rate, "plan": plan, "metric": metric}
                deltas = {}
                for family in families:
                    a = samples[plan, family][metric]
                    b = samples["local", family][metric]
                    deltas[family] = [x - y for x, y in zip(a, b, strict=True)]
                    yield dict(**keys, first=family, second="", **difference(a, b))
                for first, second in pairs:
                    yield dict(
                        **keys,
                        first=first,
                        second=second,
                        **difference(deltas[first], deltas[second]),
                    )


def evaluate(root, holds, fanin):
    freeze(root)
    for name, source, seeds, kinds in (
        ("holds", holds, HOLD_SEEDS, tuple(PATTERNS)),
        ("fanin", fanin, FANIN_SEEDS, KINDS),
    ):
        dest = root / name
        cfg = yaml.safe_load((source / "config.yaml").read_text())
        plans = load_plans(dest, cfg)
        for rate in RATES:
            (dest / str(rate)).mkdir(exist_ok=True)
        rows = evaluate_plans(
            dest, cfg, plans, seeds, PAIRS, kinds=kinds, reference=None, source=source
        )
        write_csv(dest / "penalties.csv", penalties(rows, seeds))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("holds", type=Path, help="completed calibration experiment")
    parser.add_argument("fanin", type=Path, help="completed fan-in retuning experiment")
    parser.add_argument("--workers", type=int, default=9)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="bidirectional-", dir=ROOT / "build"))
    print(root, flush=True)
    for name in ("holds", "fanin"):
        (root / name).mkdir()
    shutil.copyfile(args.fanin / "tuning.csv", root / "fanin" / "tuning.csv")
    tune(args.holds, root / "holds", args.workers, seeds=CALIBRATION)
    evaluate(root, args.holds, args.fanin)


if __name__ == "__main__":
    main()
