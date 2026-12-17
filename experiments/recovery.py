"""Pool T1 tuning traces, then deploy one depth-dependent fall rule on new seeds."""

import argparse
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

from analysis.compare import tune, write_csv, write_results
from analysis.recovery import BUDGETS, FAMILIES, TEST_SEEDS, grid, seed_means
from analysis.stress import train
from control.generate_p4_params import ROOT
from experiments.stress import KINDS, TUNE_SEEDS, Traffic
from experiments.workload import collect


def prepare(source, root, workers):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    policies = list(grid(cfg))
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (kind, seed): pool.submit(train, source / kind, seed, cfg, policies)
            for kind in KINDS
            for seed in TUNE_SEEDS
        }
        for kind in KINDS:
            directory = root / kind
            directory.mkdir()
            tuning = [row for seed in TUNE_SEEDS for row in jobs[kind, seed].result()]
            write_results(directory / "tuning.csv", tuning, "include")
            rows.extend(tuning)
    selected = tune(seed_means(rows), 50, budgets=BUDGETS, families=FAMILIES)
    write_csv(
        root / "selection.csv",
        ({"budget_pct": cap, "policy": p.label} for (cap, _), p in selected.items()),
    )
    if (1.0, "gated") not in selected:
        raise ValueError("no predictive setting fits the 1% tuning cap")
    near, far, quiet, watch, low_fall = selected[1.0, "gated"].args
    cfg["predictor"].update(near_horizon=near, far_horizon=far)
    cfg["change"] = {"quiet_packets": quiet, "watch_packets": watch, "low_fall_packets": low_fall}
    (root / "config.yaml").write_text(yaml.safe_dump(cfg))
    subprocess.run(
        ["bash", ROOT / "scripts/build.sh", "--observe", root / "config.yaml", root / "pipeline"],
        check=True,
    )


def collect_runs(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    for seed in TEST_SEEDS:
        for kind in KINDS:
            directory = root / kind / f"test-{seed}"
            print(directory, flush=True)
            collect(directory, cfg, seed, root / "pipeline", traffic=Traffic(kind, seed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="stress run with tuning traces")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory)
        return
    root = Path(tempfile.mkdtemp(prefix="recovery-", dir=ROOT / "build"))
    print(f"Recovery experiment in {root}", flush=True)
    prepare(args.directory, root, args.workers)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.recovery", "--collect", root], check=True
    )


if __name__ == "__main__":
    main()
