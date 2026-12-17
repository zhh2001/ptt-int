"""Collect common T1 tuning traffic and deploy frozen cross-rate selections."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from analysis.budgets import TEST_SEEDS, TUNE_SEEDS, freeze, tune_run
from analysis.compare import write_csv
from control.generate_p4_params import ROOT
from experiments.transfer import MIXES, RATES, collect_runs, schedule


def build(folder):
    subprocess.run(
        [
            "bash",
            ROOT / "scripts/build.sh",
            "--observe",
            folder / "config.yaml",
            folder / "pipeline",
        ],
        check=True,
    )


def prepare(root):
    shutil.copyfile(ROOT / "config/change.yaml", root / "config.yaml")
    for rate in RATES:
        for mix in MIXES:
            (root / str(rate) / mix).mkdir(parents=True)
    for split, seeds in (("tune", TUNE_SEEDS), ("test", TEST_SEEDS)):
        write_csv(root / f"{split}-schedule.csv", schedule(seeds))
    build(root)


def collect_split(root, split):
    seeds = TUNE_SEEDS if split == "tune" else TEST_SEEDS
    collect_runs(root, schedule(seeds), per_rate=split == "test", split=split)


def tune(root, workers):
    with ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = [
            pool.submit(tune_run, root, rate, mix, seed)
            for rate in RATES
            for mix in MIXES
            for seed in TUNE_SEEDS
        ]
        for job in jobs:
            job.result()
    deploy(root)


def deploy(root):
    freeze(root, TUNE_SEEDS)
    for rate in RATES:
        build(root / str(rate))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--collect", choices=("tune", "test"), help=argparse.SUPPRESS)
    parser.add_argument("--root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_split(args.root, args.collect)
        return
    root = Path(tempfile.mkdtemp(prefix="budgets-", dir=ROOT / "build"))
    print(f"Budget experiment in {root}", flush=True)
    prepare(root)
    for split in ("tune", "test"):
        if split == "test":
            tune(root, args.workers)
        subprocess.run(
            [
                "sudo",
                sys.executable,
                "-B",
                "-m",
                "experiments.budgets",
                "--collect",
                split,
                "--root",
                root,
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
