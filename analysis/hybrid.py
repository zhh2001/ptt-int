"""Evaluate depth-triggered WATCH with predictive BURST on held-out UDP batches."""

import argparse
from itertools import product
from pathlib import Path

import yaml

from analysis.batches import evaluate, pooled, save_source
from analysis.batches import freeze as freeze_plans
from analysis.calibration import CALIBRATION as HOLDS
from analysis.compare import write_csv
from analysis.floor import load_plans, tune, tuning_points
from analysis.floor import options as previous_options
from analysis.rate_control import RULES
from analysis.replay import Policy
from experiments.batches import CALIBRATION as BATCHES
from experiments.fanin import CALIBRATION as FANIN
from experiments.transfer import RATES

FAMILIES = ("hybrid", "gated", "ratelevel")
ONLINE = ("single-calibrated", "hybrid")
PAIRS = (("gated", "hybrid"), ("ratelevel", "hybrid"), ("ratelevel", "gated"))
SEEDS = tuple(range(261, 269))


def grid(cfg):
    depths = range(4, cfg["queue"]["event_threshold_packets"] + 1, 4)
    for near, depth, quiet, rule in product((1, 2, 4, 8), depths, (3, 4, 6, 8), RULES):
        yield Policy("hybrid", (near, depth, quiet, 2, 8, rule))


def score_grids(root, holds, fanin, batches, workers):
    for name, source, seeds in (
        ("holds", holds, HOLDS),
        ("fanin", fanin, FANIN),
        ("batches", batches, BATCHES),
    ):
        folder = root / name
        folder.mkdir()
        tune(source, folder, workers, seeds=seeds, grid_factory=grid)


def options(cfg):
    yield from grid(cfg)
    yield from previous_options(cfg)


def freeze(root, batches):
    source = tuning_points(batches / "source")
    target = tuning_points(batches)
    holds, fanin = (tuning_points(root / n) for n in ("holds", "fanin"))
    source.update({k: list(pooled(holds[k], fanin[k])) for k in holds})
    target.update(tuning_points(root / "batches"))
    save_source(root, source, FAMILIES)
    write_csv(
        root / "tuning.csv",
        (
            {"service_pps": r, "policy": p.label, "mae": p.mae, "cost": p.cost}
            for r in RATES
            for family in FAMILIES
            for p in target[r, family]
        ),
    )
    freeze_plans(root, FAMILIES)
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg, grid_factory=options)
    return {rate: next(iter(plans[rate][ONLINE])) for rate in RATES}


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    plans = load_plans(root, cfg, grid_factory=options)
    evaluate(root, cfg, plans, SEEDS, ONLINE, FAMILIES, PAIRS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
