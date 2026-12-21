"""Deploy the refined single settings in adjacent, balanced T1 pairs."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.refinement import grid
from control.generate_p4_params import ROOT
from experiments.joint import TRAFFIC
from experiments.online import deploy, prepare, schedule
from experiments.transfer import RATES

SEEDS = {
    "holds": tuple(range(321, 329)),
    "fanin": tuple(range(331, 339)),
    "batches": tuple(range(341, 349)),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="refined plans or a prepared run")
    parser.add_argument("--collect", action="store_true", help="resume a prepared schedule")
    args = parser.parse_args()
    if args.collect:
        deploy(args.directory, traffic=TRAFFIC)
        return
    root = Path(tempfile.mkdtemp(prefix="refined-online-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(
        args.directory,
        root,
        traffic=TRAFFIC,
        rates=RATES,
        plan="full-single-1.00",
        runs=schedule(SEEDS, RATES),
        grid_factory=grid,
    )
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.refined", root, "--collect"],
        check=True,
    )


if __name__ == "__main__":
    main()
