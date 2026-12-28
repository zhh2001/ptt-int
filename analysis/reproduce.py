"""Recover the paired deployment results from the published tables or packet records."""

import argparse
import csv
import shutil
from itertools import product
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory, mkdtemp
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "deployment"
WORKLOADS = ("holds", "fanin", "batches")
RATES = (500, 1000, 2000)


def read_pairs(path):
    """Each seed contributes all three rates, with eight seeds per traffic family."""
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    keys = {(r["workload"], int(r["service_pps"]), int(r["seed"])) for r in rows}
    expected = set()
    for workload in WORKLOADS:
        seeds = {s for w, _, s in keys if w == workload}
        if len(seeds) != 8:
            raise ValueError(f"{path}: expected eight seeds for {workload}")
        expected.update(product([workload], RATES, seeds))
    if keys != expected or len(rows) != len(expected):
        raise ValueError(f"{path}: expected one pair per workload, rate and seed")
    return rows


def mean(rows, family, field):
    return fmean(float(row[f"{family}_{field}"]) for row in rows)


def metrics(rows, family, *, replay=False):
    long = mean(rows, family, "mae50")
    short = mean(rows, family, "mae10")
    joint = (long + short) / 2
    if replay:
        separate = (mean(rows, family, "specialist50") + mean(rows, family, "specialist10")) / 2
        return joint, separate, joint - separate
    return joint, long, short, mean(rows, family, "cost")


def report(folder):
    """The balanced design gives every pair the same weight."""
    deployed = read_pairs(folder / "pairs.csv")
    replay = read_pairs(folder / "sharing-pairs.csv")
    print("Separate deployments (MAE in packets, overhead in percent)")
    print("Traffic       Policy         Joint     50 ms     10 ms  Overhead")
    for workload in (*WORKLOADS, "all"):
        rows = [r for r in deployed if workload in ("all", r["workload"])]
        for family in ("prompt", "instant"):
            values = metrics(rows, family)
            print(f"{workload:14}{family:10}" + "".join(f"{v:10.4f}" for v in values))
    ptt, depth = (metrics(deployed, f)[0] for f in ("prompt", "instant"))
    print(f"Relative reduction in joint MAE: {100 * (depth - ptt) / depth:.1f}%")
    print("\nCross-replay (packets)")
    print("Policy                 Joint  Separate   Sharing")
    p, d = (metrics(replay, f, replay=True) for f in ("prompt", "instant"))
    gap = [y - x for x, y in zip(p, d, strict=True)]
    for label, values in (("prompt", p), ("instant", d), ("instant - prompt", gap)):
        print(f"{label:18}" + "".join(f"{v:10.4f}" for v in values))


def baseline_results(runs, output):
    """Score the 72 test histories at the original frozen budget selections."""
    from analysis import baselines
    from analysis.compare import write_csv

    sources = {"holds": "calibration", "fanin": "retune", "batches": "hybrid"}
    results = {}
    for name, (_, seeds, kinds) in baselines.WORKLOADS.items():
        folder = output / name
        folder.mkdir()
        shutil.copyfile(DATA.parent / "baselines" / name / "plans.csv", folder / "plans.csv")
        results[name] = baselines.evaluate(folder, runs / sources[name], seeds, kinds)
    means, gaps = baselines.aggregate(results)
    write_csv(output / "summary.csv", means)
    write_csv(output / "differences.csv", gaps)


def replay_records(study):
    """Rescore the archived histories with the original analysis routines."""
    from analysis import immediate_online, joint, online

    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    output = Path(mkdtemp(prefix=study + "-", dir=build))
    print(f"Writing replay results to {output}", flush=True)
    source = DATA / "runs.zip" if study == "deployment" else ROOT / "data/captures" / f"{study}.zip"
    with TemporaryDirectory(dir=build) as directory:
        runs = Path(directory)
        with ZipFile(source) as archive:
            archive.extractall(runs)
        if study == "deployment":
            immediate_online.analyze(runs, output)
        elif study == "baselines":
            baseline_results(runs, output)
        elif study == "joint":
            for name in WORKLOADS:
                (output / name).mkdir()
                shutil.copyfile(runs / name / "plans.csv", output / name / "plans.csv")
            joint.evaluate(output, workers=3, source=runs)
        else:
            online.analyze(runs, output, refined=study == "refined-online")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay",
        nargs="?",
        const="deployment",
        choices=("deployment", "baselines", "joint", "online", "refined-online"),
        help="rescore packet records for the selected study (default: paired deployments)",
    )
    args = parser.parse_args()
    if args.replay is None:
        report(DATA)
    else:
        output = replay_records(args.replay)
        if args.replay == "deployment":
            report(output)


if __name__ == "__main__":
    main()
