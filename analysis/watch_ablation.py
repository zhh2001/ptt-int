"""Toggle instantaneous WATCH entry at each of two frozen operating points."""

import argparse
import csv
import tempfile
from pathlib import Path

from analysis.baselines import WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.fast_watch import PLANS, evaluate
from analysis.gap_model import group
from analysis.generalization import average
from control.generate_p4_params import ROOT

FAMILIES = ("gated", "fast")
METRICS = (
    "early",
    "early_under",
    "quiet_under",
    "early_watch",
    "last10",
    "mae10",
    "miss",
    "extra_bytes",
    "crossing_bytes",
    "miss_bytes",
)


def crossed_plans(rows):
    """Keep the source policy's parameters and whole-run probability in both arms."""
    for row in rows:
        origin = row["family"]
        if origin not in FAMILIES or row["plan"] not in PLANS:
            continue
        name, args = row["policy"].split("-", 1)
        if name != origin:
            raise ValueError("policy and parameter source disagree")
        for family in FAMILIES:
            yield {
                "service_pps": row["service_pps"],
                "plan": row["plan"] + "/" + origin,
                "family": family,
                "policy": family + "-" + args,
                "probability": row["probability"],
            }


def run_means(rows):
    """Average equal-size patterns but sum their bytes before averaging runs."""
    pooled = (r for r in rows if r["service_pps"] == "all")
    for (plan, family, seed), patterns in group(
        pooled, "plan", "family", "seed"
    ).items():
        metrics = average(patterns)
        for k in ("extra_bytes", "miss_bytes"):
            metrics[k] = sum(r[k] for r in patterns)
        metrics["crossing_bytes"] = metrics["extra_bytes"] - metrics["miss_bytes"]
        yield {
            "plan": plan,
            "family": family,
            "seed": seed,
            "service_pps": "all",
            **metrics,
        }


def swap_factors(row):
    """Compare the parameter sources with the trigger held fixed instead."""
    mode, origin = row["plan"].split("/")
    return dict(row, plan=mode + "/" + row["family"], family=origin)


def contrasts(gaps, fixed):
    """Both comparisons subtract the original setting from the fast WATCH setting."""
    for gap in gaps:
        plan, setting = gap["plan"].split("/")
        yield {
            "plan": plan,
            fixed: setting,
            **{k: v for k, v in gap.items() if k not in ("plan", "family")},
        }


def compare(root, previous, sources):
    for workload in WORKLOADS:
        folder = root / workload
        folder.mkdir()
        with (previous / workload / "plans.csv").open(newline="") as stream:
            write_csv(folder / "plans.csv", crossed_plans(csv.DictReader(stream)))
    results = evaluate(root, sources, (("fast", "gated"),))
    scores = {w: list(run_means(rows)) for w, rows in results.items()}
    means, gaps = aggregate(scores, extra_metrics=METRICS)
    write_csv(root / "summary.csv", means)
    write_csv(root / "trigger.csv", contrasts(gaps, "fixed_parameters"))
    transposed = {w: [swap_factors(r) for r in rows] for w, rows in scores.items()}
    _, changes = aggregate(transposed, extra_metrics=METRICS)
    write_csv(root / "parameters.csv", contrasts(changes, "fixed_trigger"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path, help="completed fast WATCH comparison")
    parser.add_argument("--holds", type=Path, required=True)
    parser.add_argument("--retune", type=Path, required=True)
    parser.add_argument("--hybrid", type=Path, required=True)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="watch-ablation-", dir=ROOT / "build"))
    print(root, flush=True)
    compare(
        root,
        args.previous,
        {"holds": args.holds, "fanin": args.retune, "batches": args.hybrid},
    )
