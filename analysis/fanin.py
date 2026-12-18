"""Evaluate transferred and locally cost-matched samplers on UDP fan-in."""

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import yaml

from analysis.calibration import PAIRS
from analysis.compare import bootstrap_interval, write_csv
from analysis.floor import FAMILIES, load_plans
from analysis.generalization import evaluate_plans
from experiments.fanin import KINDS, SEEDS
from experiments.transfer import RATES

PLANS = (("transfer", "transfer.csv"), ("local", "frozen.csv"))
SEGMENTS = ("first25", "next15", "last10")


def plans(root, cfg):
    """Reuse only the prior 1% calibration and its counterpart on this workload."""
    selected = {rate: {} for rate in RATES}
    for plan, filename in PLANS:
        source = load_plans(root, cfg, filename)
        for rate in RATES:
            for family in FAMILIES:
                selected[rate][plan, family] = source[rate]["matched", family]
    return selected


def contributions(rows):
    """Pair temporal error contributions using the full 50 ms denominator."""
    groups = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        key = row["service_pps"], row["plan"]
        groups[key][row["seed"]][row["family"], row["kind"]] = row
    for (rate, plan), runs in groups.items():
        for first, second in PAIRS:
            for kind in (*KINDS, "mean"):
                patterns = KINDS if kind == "mean" else (kind,)
                for segment in SEGMENTS:
                    deltas = [
                        fmean(run[first, k][segment] - run[second, k][segment] for k in patterns)
                        for _, run in sorted(runs.items())
                    ]
                    _, delta, lo, hi = bootstrap_interval(deltas)
                    yield {
                        "service_pps": rate,
                        "plan": plan,
                        "first": first,
                        "second": second,
                        "kind": kind,
                        "segment": segment,
                        "difference": delta,
                        "lo95": lo,
                        "hi95": hi,
                    }


def analyze(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    rows = evaluate_plans(root, cfg, plans(root, cfg), SEEDS, PAIRS, kinds=KINDS, reference=None)
    write_csv(root / "contributions.csv", contributions(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
