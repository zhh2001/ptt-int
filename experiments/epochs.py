"""Confirm rate-normalized updates on the T1 bottleneck with new balanced traffic."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from analysis.compare import write_csv
from analysis.recovery import load_selection
from control.generate_p4_params import ROOT
from experiments.transfer import RATES, collect_runs, schedule
from experiments.workload import SERVICE_PPS

CONFIRM_SEEDS = tuple(range(101, 109))


def normalized_config(cfg, rate):
    """Preserve the nominal number of service opportunities per update on t1s2:2."""
    interval = cfg["predictor"]["epoch_us"] * SERVICE_PPS // rate
    return dict(cfg, port_epoch={"switch_id": 2, "egress_port": 2, "epoch_us": interval})


def confirmation_schedule():
    return schedule(CONFIRM_SEEDS, ("balanced",))


def prepare(source, root):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    selected = load_selection(source, cfg)
    if "port_epoch" in cfg or (1.0, "levelgated") not in selected:
        raise ValueError("expected a fixed-epoch transfer run with the 1% static control")
    for filename in ("config.yaml", "selection.csv"):
        shutil.copyfile(source / filename, root / filename)
    write_csv(root / "schedule.csv", confirmation_schedule())
    for rate in RATES:
        folder = root / str(rate)
        (folder / "balanced").mkdir(parents=True)
        config = folder / "config.yaml"
        config.write_text(yaml.safe_dump(normalized_config(cfg, rate)))
        subprocess.run(
            ["bash", ROOT / "scripts/build.sh", "--observe", config, folder / "pipeline"],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="fixed-epoch transfer run")
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory, confirmation_schedule(), per_rate=True)
        return
    root = Path(tempfile.mkdtemp(prefix="epochs-", dir=ROOT / "build"))
    print(f"Epoch experiment in {root}", flush=True)
    prepare(args.directory, root)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.epochs", "--collect", root], check=True
    )


if __name__ == "__main__":
    main()
