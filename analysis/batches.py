"""Freeze and compare whole-run mixtures and single policies on batched traffic."""

import argparse
import csv
from pathlib import Path

import yaml

from analysis.bidirectional import penalties, selections
from analysis.calibration import PAIRS
from analysis.compare import write_csv
from analysis.floor import FAMILIES, load_plans, tuning_points
from analysis.frontier import Point, frontier, weights
from analysis.generalization import score_plans, write_tables
from analysis.replay import online_policy
from experiments.batches import KINDS, SEEDS
from experiments.transfer import RATES


def pooled(a, b):
    """Give each source workload equal weight for every candidate."""
    other = {p.label: p for p in b}
    if {p.label for p in a} != other.keys():
        raise ValueError("source grids differ")
    for p in a:
        q = other[p.label]
        yield Point((p.cost + q.cost) / 2, (p.mae + q.mae) / 2, p.label)


def best(points):
    feasible = (p for p in points if p.cost <= 1)
    return min(feasible, key=lambda p: (p.mae, p.cost, p.label))


def choice(rate, plan, family, p, probability=1.0):
    return {
        "service_pps": rate,
        "plan": plan,
        "family": family,
        "target_pct": 1.0,
        "policy": p.label,
        "probability": probability,
        "selection_cost": p.cost,
    }


def save_source(root, grids, families):
    source = root / "source"
    source.mkdir()
    scores, plans = [], []
    for rate in RATES:
        for family in families:
            points = grids[rate, family]
            for p in points:
                scores.append(
                    {"service_pps": rate, "policy": p.label, "mae": p.mae, "cost": p.cost}
                )
            for p, w in weights(frontier(points), 1.0):
                plans.append(choice(rate, "transfer", family, p, w))
            plans.append(choice(rate, "single-transfer", family, best(points)))
    write_csv(source / "tuning.csv", scores)
    write_csv(source / "plans.csv", plans)


def prepare(directory, root):
    holds, fanin = (tuning_points(directory / name) for name in ("holds", "fanin"))
    grids = {k: list(pooled(holds[k], fanin[k])) for k in holds}
    save_source(root, grids, FAMILIES)
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    selected = load_plans(root / "source", cfg)
    return {r: next(iter(selected[r]["single-transfer", "gated"])) for r in RATES}


def single_selections(source, target):
    """Rank the target-feasible candidates by either source or target error."""
    costs = {p.label: p.cost for p in target}
    calibrated = best(Point(costs[p.label], p.mae, p.label) for p in source)
    return calibrated, best(target)


def freeze(root, families=FAMILIES):
    source = tuning_points(root / "source")
    target = tuning_points(root)
    with (root / "source" / "plans.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    for rate in RATES:
        original = {f: source[rate, f] for f in families}
        local = {f: target[rate, f] for f in families}
        for row in selections(original, local):
            if row["plan"] != "transfer":
                rows.append({"service_pps": rate, **row})
        for family in families:
            calibrated, tuned = single_selections(original[family], local[family])
            rows.append(choice(rate, "single-calibrated", family, calibrated))
            rows.append(choice(rate, "single-local", family, tuned))
    write_csv(root / "plans.csv", rows)


def evaluate(root, cfg, plans, seeds, online, families=FAMILIES, pairs=PAIRS):
    for rate in RATES:
        deployed = yaml.safe_load((root / str(rate) / "config.yaml").read_text())
        if plans[rate][online] != {online_policy(deployed): 1.0}:
            raise ValueError(f"{rate}: unexpected online sampler")
    kinds = tuple(KINDS)
    scores = score_plans(root, cfg, plans, seeds, kinds)
    for mode in ("mixture", "single"):
        dest = root / mode
        dest.mkdir(exist_ok=True)
        rows = [
            dict(r, plan=r["plan"].removeprefix("single-"))
            for r in scores
            if r["plan"].startswith("single-") == (mode == "single")
        ]
        write_tables(dest, rows, seeds, pairs, kinds)
        write_csv(
            dest / "penalties.csv", penalties(rows, seeds, families=families, pairs=pairs[:2])
        )


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg)
    evaluate(root, cfg, plans, SEEDS, ("single-transfer", "gated"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
