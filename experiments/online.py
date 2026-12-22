"""Run paired T1 deployments of the frozen predictive and depth samplers."""

import argparse
import csv
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from analysis.baselines import grid
from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.floor import load_plans
from analysis.replay import online_policy
from control.generate_p4_params import ROOT
from experiments.batches import BatchTraffic
from experiments.budgets import build
from experiments.generalization import PairedTraffic
from experiments.workload import collect

RATES = (500, 2000)
FAMILIES = ("gated", "ratelevel")
TRAFFIC = {"holds": PairedTraffic, "batches": BatchTraffic}
SEEDS = {"holds": tuple(range(271, 279)), "batches": tuple(range(281, 289))}


def schedule(seeds_by_workload=SEEDS, rates=RATES, *, families=FAMILIES):
    """Keep deployments adjacent and balance which sampler runs first in each cell."""
    rng = random.Random(2027)
    pairs = []
    for workload, seeds in seeds_by_workload.items():
        for rate in rates:
            first = set(rng.sample(seeds, len(seeds) // 2))
            for seed in seeds:
                order = families if seed in first else families[::-1]
                pairs.append((workload, rate, seed, order))
    rng.shuffle(pairs)
    for i, (workload, rate, seed, order) in enumerate(pairs, 1):
        for position, family in enumerate(order, 1):
            yield {
                "pair": i,
                "workload": workload,
                "service_pps": rate,
                "seed": seed,
                "position": position,
                "family": family,
            }


def prepare(
    baselines,
    root,
    *,
    traffic=TRAFFIC,
    rates=RATES,
    plan="single-1.00",
    runs=None,
    grid_factory=grid,
    families=FAMILIES,
):
    cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
    write_csv(
        root / "schedule.csv",
        schedule(rates=rates, families=families) if runs is None else runs,
    )
    records = []
    for name in traffic:
        plans = load_plans(baselines / name, cfg, grid_factory=grid_factory)
        for rate in rates:
            for family in families:
                choices = plans[rate][plan, family]
                if list(choices.values()) != [1.0]:
                    raise ValueError("expected one frozen configuration per deployment")
                policy = next(iter(choices))
                selected = sampler_config(cfg, rate, policy)
                if online_policy(selected) != policy:
                    raise ValueError(f"deployment mismatch for {policy.label}")
                folder = root / name / str(rate) / family
                folder.mkdir(parents=True)
                (folder / "config.yaml").write_text(yaml.safe_dump(selected))
                build(folder)
                records.append(
                    {
                        "workload": name,
                        "service_pps": rate,
                        "family": family,
                        "policy": policy.label,
                    }
                )
    write_csv(root / "policies.csv", records)


def collect_complete(directory, cfg, seed, pipeline, traffic, rate):
    """Retain incomplete captures and retry the same packet schedule."""
    incomplete = 0
    for attempt in range(3):
        if directory.exists():
            while (
                backup := directory.with_name(f"failed-{incomplete}-{directory.name}")
            ).exists():
                incomplete += 1
            directory.rename(backup)
            print(f"Saved incomplete run in {backup}", flush=True)
        try:
            collect(
                directory,
                cfg,
                seed,
                pipeline,
                traffic=traffic(seed, rate),
                service_pps=rate,
            )
            (directory / "complete").touch()
            break
        except subprocess.TimeoutExpired as exc:
            if attempt == 2 or "tcpdump" not in exc.cmd:
                raise


def deploy(root, *, traffic=TRAFFIC):
    with (root / "schedule.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            name, rate, seed = (
                row["workload"],
                int(row["service_pps"]),
                int(row["seed"]),
            )
            folder = root / name / str(rate) / row["family"]
            directory = folder / f"test-{seed}"
            if (directory / "complete").is_file():
                continue
            cfg = yaml.safe_load((folder / "config.yaml").read_text())
            label = row.get("run") or f"Pair {row['pair']}.{row['position']}"
            print(f"{label} {name} {rate} {row['family']} seed {seed}", flush=True)
            collect_complete(directory, cfg, seed, folder / "pipeline", traffic[name], rate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        type=Path,
        help="baseline comparison or prepared run with --collect",
    )
    parser.add_argument("--collect", action="store_true")
    args = parser.parse_args()
    if args.collect:
        deploy(args.directory)
        return
    root = Path(tempfile.mkdtemp(prefix="online-", dir=ROOT / "build"))
    print(root, flush=True)
    prepare(args.directory, root)
    subprocess.run(
        ["sudo", sys.executable, "-B", "-m", "experiments.online", root, "--collect"],
        check=True,
    )


if __name__ == "__main__":
    main()
