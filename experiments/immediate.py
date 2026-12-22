"""Deploy the frozen immediate-recovery and per-departure samplers in paired T1 runs."""

import argparse
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

from analysis.compare import write_csv
from analysis.immediate import variants
from control.generate_p4_params import ROOT
from experiments.joint import TRAFFIC
from experiments.online import deploy, prepare, schedule
from experiments.transfer import RATES

FAMILIES = ("prompt", "instant")
SEEDS = {
    "holds": tuple(range(351, 359)),
    "fanin": tuple(range(361, 369)),
    "batches": tuple(range(371, 379)),
}


def freeze(source, root):
    """Save the joint selections and their single-window references before collection."""
    for name in TRAFFIC:
        target = root / name
        target.mkdir()
        with (source / name / "plans.csv").open(newline="") as stream:
            rows = [
                row
                for row in csv.DictReader(stream)
                if row["family"] in FAMILIES
                and row["plan"] in ("single-0", "single-50", "single-100")
            ]
        for rate in RATES:
            for family in FAMILIES:
                cell = [
                    r for r in rows if int(r["service_pps"]) == rate and r["family"] == family
                ]
                if sorted(r["plan"] for r in cell) != ["single-0", "single-100", "single-50"]:
                    raise ValueError(
                        f"missing or duplicate single setting for {name}/{rate}/{family}"
                    )
                if any(float(r["probability"]) != 1 for r in cell):
                    raise ValueError("expected a single configuration per objective")
        write_csv(target / "plans.csv", rows)
    prepare(
        root,
        root,
        traffic=TRAFFIC,
        rates=RATES,
        families=FAMILIES,
        plan="single-50",
        runs=schedule(SEEDS, RATES, families=FAMILIES),
        grid_factory=variants,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="previous replay plans or a prepared run")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect", action="store_true", help="resume a prepared schedule")
    mode.add_argument(
        "--prepare-only", action="store_true", help="freeze and compile without sending"
    )
    args = parser.parse_args()
    if args.collect:
        deploy(args.directory, traffic=TRAFFIC)
        return
    root = Path(tempfile.mkdtemp(prefix="immediate-online-", dir=ROOT / "build"))
    print(root, flush=True)
    freeze(args.directory, root)
    if not args.prepare_only:
        subprocess.run(
            ["sudo", sys.executable, "-B", "-m", "experiments.immediate", root, "--collect"],
            check=True,
        )


if __name__ == "__main__":
    main()
