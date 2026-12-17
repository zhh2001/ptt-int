"""Confirm the shared predictive selection against rate-aware depth controls."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.compare import write_csv
from analysis.rate_control import CONFIRM_SEEDS, tune
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.transfer import MIXES, RATES, collect_runs, schedule


def prepare(source, root):
    shutil.copyfile(source / "config.yaml", root / "config.yaml")
    shutil.copyfile(source / "selection.csv", root / "baseline.csv")
    write_csv(root / "schedule.csv", schedule(CONFIRM_SEEDS))
    for rate in RATES:
        folder = root / str(rate)
        for mix in MIXES:
            (folder / mix).mkdir(parents=True)
        shutil.copyfile(source / str(rate) / "config.yaml", folder / "config.yaml")
        build(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed cross-rate budget experiment")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory, schedule(CONFIRM_SEEDS), per_rate=True)
        return
    root = Path(tempfile.mkdtemp(prefix="rate-control-", dir=ROOT / "build"))
    print(f"Rate-aware control experiment in {root}", flush=True)
    prepare(args.directory, root)
    tune(args.directory, root, args.workers)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.rate_control", "--collect", root],
        check=True,
    )


if __name__ == "__main__":
    main()
