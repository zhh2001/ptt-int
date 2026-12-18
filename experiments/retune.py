"""Retune all four families on fan-in calibration runs and collect fresh T1 traces."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.floor import tune
from analysis.retune import SEEDS, freeze
from control.generate_p4_params import ROOT
from experiments.fanin import CALIBRATION, FanInTraffic
from experiments.floor import deploy
from experiments.shapes import collect_runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed UDP fan-in experiment")
    parser.add_argument("--workers", type=int, default=9)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory, SEEDS, "test", traffic_factory=FanInTraffic)
        return
    root = Path(tempfile.mkdtemp(prefix="retune-", dir=ROOT / "build"))
    print(root, flush=True)
    shutil.copyfile(args.directory / "config.yaml", root / "config.yaml")
    shutil.copyfile(args.directory / "frozen.csv", root / "cost-only.csv")
    tune(args.directory, root, args.workers, seeds=CALIBRATION)
    deploy(root, freeze(root), seeds=SEEDS)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.retune", root, "--collect"], check=True
    )


if __name__ == "__main__":
    main()
