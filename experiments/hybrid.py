"""Run depth-triggered WATCH and predictive BURST on fresh T1 batch traffic."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.hybrid import SEEDS, freeze, score_grids
from control.generate_p4_params import ROOT
from experiments.batches import BatchTraffic
from experiments.floor import deploy
from experiments.shapes import collect_runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", type=Path, help="completed batch experiment")
    parser.add_argument("--holds", type=Path, help="controlled calibration experiment")
    parser.add_argument("--fanin", type=Path, help="fan-in calibration experiment")
    parser.add_argument("--workers", type=int, default=9)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.batches, SEEDS, "test", traffic_factory=BatchTraffic)
        return
    if not args.holds or not args.fanin:
        parser.error("both --holds and --fanin are required for tuning")
    root = Path(tempfile.mkdtemp(prefix="hybrid-", dir=ROOT / "build"))
    print(root, flush=True)
    shutil.copyfile(args.batches / "config.yaml", root / "config.yaml")
    score_grids(root, args.holds, args.fanin, args.batches, args.workers)
    deploy(root, freeze(root, args.batches), seeds=SEEDS)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.hybrid", root, "--collect"], check=True
    )


if __name__ == "__main__":
    main()
