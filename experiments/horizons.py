"""Test independent prediction horizons at the 2,000 packets/s T1 bottleneck."""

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
from experiments.epochs import normalized_config
from experiments.transfer import MIXES, collect_runs, schedule

RATE = 2000
SEEDS = tuple(range(111, 119))
PRIMARY = "far"
HORIZONS = {"original": (4, 16), "far": (4, 32), "near": (8, 16), "both": (8, 32)}


def settings(cfg, mode):
    if mode == "fixed":
        return cfg
    local = normalized_config(cfg, RATE)
    near, far = HORIZONS[mode]
    local["port_epoch"].update(near_horizon=near, far_horizon=far)
    return local


def horizon_schedule():
    return (cell for cell in schedule(SEEDS) if cell["rate"] == RATE)


def prepare(source, root):
    cfg = yaml.safe_load((source / "config.yaml").read_text())
    selected = load_selection(source, cfg)
    if (
        "port_epoch" in cfg
        or cfg["predictor"]["epoch_us"] != 5000
        or selected[1.0, "gated"].args[:2] != HORIZONS["original"]
        or (1.0, "levelgated") not in selected
    ):
        raise ValueError("expected the original 5 ms transfer run with the 1% selections")
    for filename in ("config.yaml", "selection.csv"):
        shutil.copyfile(source / filename, root / filename)
    write_csv(root / "schedule.csv", horizon_schedule())
    folder = root / str(RATE)
    for mix in MIXES:
        (folder / mix).mkdir(parents=True)
    config = folder / "config.yaml"
    config.write_text(yaml.safe_dump(settings(cfg, PRIMARY)))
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
        collect_runs(args.directory, horizon_schedule(), per_rate=True)
        return
    root = Path(tempfile.mkdtemp(prefix="horizons-", dir=ROOT / "build"))
    print(f"Horizon experiment in {root}", flush=True)
    prepare(args.directory, root)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.horizons", "--collect", root], check=True
    )


if __name__ == "__main__":
    main()
