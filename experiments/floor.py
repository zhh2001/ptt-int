"""Run a high-depth sampling floor on controlled queue shapes."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.floor import SEEDS, freeze, tune
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.shapes import cells, collect_runs
from experiments.transfer import RATES


def deploy(root, online, *, seeds=SEEDS):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    write_csv(root / "schedule.csv", cells(seeds))
    for rate in RATES:
        folder = root / str(rate)
        folder.mkdir()
        selected = sampler_config(cfg, rate, online[rate])
        (folder / "config.yaml").write_text(yaml.safe_dump(selected))
        build(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="completed controlled shape experiment")
    parser.add_argument("--workers", type=int, default=9)
    parser.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.collect:
        collect_runs(args.directory, SEEDS, "test")
        return
    root = Path(tempfile.mkdtemp(prefix="floor-", dir=ROOT / "build"))
    print(root, flush=True)
    shutil.copyfile(args.directory / "config.yaml", root / "config.yaml")
    tune(args.directory, root, args.workers)
    deploy(root, freeze(root))
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.floor", root, "--collect"], check=True
    )


if __name__ == "__main__":
    main()
