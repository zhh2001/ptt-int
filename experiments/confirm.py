"""Run the frozen asymmetric sampler online and replay its peers on new seeds."""

import argparse
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from analysis.compare import ABLATIONS, FAMILIES, evaluate_frozen
from analysis.replay import candidates
from control.generate_p4_params import ROOT
from experiments.workload import collect

CONFIRM_SEEDS = tuple(range(51, 59))
WINDOWS = (50, 10, 25)


def freeze(source):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    grid = {p.label: p for p in candidates(cfg)}
    chosen = {}
    with (source / "comparison.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if not row["budget_pct"]:
                continue
            if (row["primary_ms"], row["window_ms"], row["same_us"]) == ("50", "50", "include"):
                p = grid[row["policy"]]
                chosen[float(row["budget_pct"]), p.name] = p
    if (1.0, "asym") not in chosen:
        raise ValueError("no asymmetric configuration for the 1% cap and 50 ms objective")
    near, far, quiet, watch, fall = chosen[1.0, "asym"].args
    cfg["predictor"].update(near_horizon=near, far_horizon=far)
    cfg["change"] = {"quiet_packets": quiet, "watch_packets": watch, "fall_packets": fall}
    return cfg, chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        root = args.directory
        cfg = yaml.safe_load((root / "config.yaml").read_text())
        for seed in CONFIRM_SEEDS:
            collect(root / f"test-{seed}", cfg, seed, root / "pipeline")
        return

    cfg, chosen = freeze(args.directory)
    root = Path(tempfile.mkdtemp(prefix="confirm-", dir=ROOT / "build"))
    print(f"Confirmation in {root}", flush=True)
    (root / "config.yaml").write_text(yaml.safe_dump(cfg))
    subprocess.run(
        ["bash", ROOT / "scripts/build.sh", "--observe", root / "config.yaml", root / "pipeline"],
        check=True,
    )
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.confirm", "--collect", root], check=True
    )

    evaluate_frozen(root, cfg, chosen, CONFIRM_SEEDS, WINDOWS, "include", ABLATIONS + FAMILIES)


if __name__ == "__main__":
    main()
