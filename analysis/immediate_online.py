"""Evaluate paired state-update deployments and replay single-window references."""

import argparse
import random
import tempfile
from pathlib import Path
from statistics import fmean

import yaml

from analysis import crossing_visibility, online
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.gap_model import group
from analysis.generalization import paired_interval
from analysis.immediate import variants
from control.generate_p4_params import ROOT
from experiments.immediate import FAMILIES, RATES, SEEDS

COMPONENTS = (
    "joint",
    "separate",
    "extra",
    "mae50",
    "mae10",
    "cost",
    "specialist50",
    "specialist10",
    "specialist_cost50",
    "specialist_cost10",
)


def reference_settings(root):
    """Read the 50 ms and 10 ms settings frozen before the paired runs."""
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    settings = {}
    for name in SEEDS:
        plans = load_plans(root / name, cfg, grid_factory=variants)
        for rate in RATES:
            cell = settings[name, rate] = {}
            for family in FAMILIES:
                for ms, share in ((50, 0), (10, 100)):
                    choices = plans[rate][f"single-{share}", family]
                    if list(choices.values()) != [1.0]:
                        raise ValueError(
                            f"expected one {ms} ms setting for {name}/{rate}/{family}"
                        )
                    cell[family, ms] = sampler_config(cfg, rate, next(iter(choices)))
    return settings


def sharing_pairs(scores, *, shared_trace=False):
    """Pair samplers on the same trace or average both directions of a cross-replay."""
    pred, depth = FAMILIES
    for key, data in group(scores, *online.PAIR).items():
        pair = dict(zip(online.PAIR, key, strict=True))
        expected = {data[0]["deployed"]} if shared_trace else set(FAMILIES)
        for family in FAMILIES:
            rows = [r for r in data if r["sampler"] == family]
            if len(rows) != len(expected) or {r["deployed"] for r in rows} != expected:
                raise ValueError(f"incomplete cross-replay for {key}")
            for metric in COMPONENTS:
                pair[f"{family}_{metric}"] = fmean(r[metric] for r in rows)
        for metric in COMPONENTS:
            pair[metric] = pair[f"{depth}_{metric}"] - pair[f"{pred}_{metric}"]
        yield pair


def summarize_sharing(pairs, seeds=SEEDS):
    draws = online.seed_draws(seeds)
    for workload, rate, data in online.summary_cells(pairs):
        groups = group(data, "workload", "seed")
        for metric in COMPONENTS:
            yield {
                "workload": workload,
                "service_pps": rate,
                "pairs": len(data),
                "metric": metric,
                **{f: fmean(r[f"{f}_{metric}"] for r in data) for f in FAMILIES},
                **online.seed_interval(data, groups, workload, metric, draws),
            }


def first_pass_check(pairs, *, families=FAMILIES):
    """Resample complete seed vectors, keeping each rate equally weighted after exclusions."""
    rng = random.Random(2027)
    cells = {}
    for (workload,), data in group(pairs, "workload").items():
        seeds = sorted({p["seed"] for p in data})
        retained = {
            rate: {r["seed"]: r for r in rows if online.first_pass(r, families)}
            for (rate,), rows in group(data, "service_pps").items()
        }
        if not all(retained.values()):
            raise ValueError(f"{workload}: no first-pass pair at one or more rates")
        # A draw needs at least one retained pair in each rate cell.
        samples = [seeds]
        while len(samples) <= 5000:
            sample = rng.choices(seeds, k=len(seeds))
            if all(set(sample).intersection(cell) for cell in retained.values()):
                samples.append(sample)
        for rate, rows in retained.items():
            cells[workload, rate] = [
                [rows[s] for s in sample if s in rows] for sample in samples
            ]

    for contrast in ("deployed", "fixed"):
        for metric in ("joint", "cost"):
            key = f"{contrast}_{metric}"
            estimates = {
                cell: [fmean(r[key] for r in sample) for sample in samples]
                for cell, samples in cells.items()
            }
            for workload, rate, data in online.summary_cells(pairs):
                matching = {(row["workload"], row["service_pps"]) for row in data}
                selected = [values for cell, values in estimates.items() if cell in matching]
                yield {
                    "workload": workload,
                    "service_pps": rate,
                    "pairs": sum(len(cells[cell][0]) for cell in matching),
                    "metric": metric,
                    "contrast": contrast,
                    **paired_interval([fmean(a) for a in zip(*selected, strict=True)]),
                }


def analyze(root, output):
    scores = online.analyze(
        root,
        output,
        refined=True,
        families=FAMILIES,
        seeds_by_workload=SEEDS,
        specialists=reference_settings(root),
        first_pass_check=first_pass_check,
    )
    pairs = list(sharing_pairs(scores))
    write_csv(output / "sharing-pairs.csv", pairs)
    write_csv(output / "sharing.csv", summarize_sharing(pairs))
    events = list(crossing_visibility.collect(root))
    write_csv(output / "alarms.csv", events)
    write_csv(output / "visibility.csv", crossing_visibility.summary(events))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="immediate-analysis-", dir=ROOT / "build"))
    print(folder, flush=True)
    analyze(args.root, folder)


if __name__ == "__main__":
    main()
