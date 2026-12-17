"""Measure independent link costs before testing frozen mixtures on T1."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.calibration import CALIBRATION, SEEDS, freeze
from analysis.compare import write_csv
from control.generate_p4_params import ROOT
from experiments.generalization import PairedTraffic, prepare
from experiments.shapes import cells, collect_runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="matched trajectory experiment")
    parser.add_argument("--collect", choices=("calibrate", "test"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        seeds = CALIBRATION if args.collect == "calibrate" else SEEDS
        if args.collect == "test" and not (args.directory / "frozen.csv").is_file():
            raise ValueError("freeze the calibration weights before testing")
        collect_runs(args.directory, seeds, args.collect, traffic_factory=PairedTraffic)
        return
    root = Path(tempfile.mkdtemp(prefix="calibration-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(args.directory, root, seeds=SEEDS)
    write_csv(root / "calibration-schedule.csv", cells(CALIBRATION))
    cmd = ["sudo", sys.executable, "-B", "-m", "experiments.calibration", root, "--collect"]
    subprocess.run([*cmd, "calibrate"], check=True)
    freeze(root, CALIBRATION)
    subprocess.run([*cmd, "test"], check=True)


if __name__ == "__main__":
    main()
