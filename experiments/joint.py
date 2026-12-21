"""Collect fresh T1 traces with balanced online settings tuned for both queries."""

import argparse
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.joint import SEEDS, freeze
from control.generate_p4_params import ROOT
from experiments.batches import BatchTraffic
from experiments.fanin import FanInTraffic
from experiments.generalization import PairedTraffic
from experiments.online import FAMILIES, deploy, prepare
from experiments.transfer import RATES

TRAFFIC = {"holds": PairedTraffic, "fanin": FanInTraffic, "batches": BatchTraffic}


def schedule(seeds_by_workload=SEEDS):
    rng = random.Random(2027)
    runs = []
    for workload, seeds in seeds_by_workload.items():
        for rate in RATES:
            predictive = set(rng.sample(seeds, len(seeds) // 2))
            for seed in seeds:
                runs.append(
                    dict(
                        workload=workload,
                        service_pps=rate,
                        seed=seed,
                        family=FAMILIES[0] if seed in predictive else FAMILIES[1],
                    )
                )
    rng.shuffle(runs)
    for i, run in enumerate(runs, 1):
        yield dict(run=i, **run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="window tuning scores or prepared run")
    parser.add_argument("--collect", action="store_true", help="resume a prepared schedule")
    args = parser.parse_args()
    if args.collect:
        deploy(args.directory, traffic=TRAFFIC)
        return
    root = Path(tempfile.mkdtemp(prefix="joint-", dir=ROOT / "build"))
    print(root, flush=True)
    freeze(args.directory, root)
    prepare(root, root, traffic=TRAFFIC, rates=RATES, plan="single-50", runs=schedule())
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.joint", root, "--collect"],
        check=True,
    )


if __name__ == "__main__":
    main()
