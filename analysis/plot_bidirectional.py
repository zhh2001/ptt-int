"""Show absolute performance and paired changes from target-specific tuning."""

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import fmean, stdev

import matplotlib.pyplot as plt

from analysis.plot_calibration import paired
from analysis.plot_floor import STYLES, panels, read
from experiments.transfer import RATES

TARGETS = {"fanin": "Controlled to fan-in", "holds": "Fan-in to controlled"}
BATCHES = {"mixture": "Whole-run mixture", "single": "Single configuration"}
PLANS = {"transfer": "Direct", "calibrated": "Cost only", "local": "Retuned"}


def mark(ax, family, index, value, lo, hi, styles=STYLES):
    _, marker, color = styles[family]
    x = index + (list(styles).index(family) - (len(styles) - 1) / 2) * 0.18
    ax.vlines(x, lo, hi, color=color, lw=1.1)
    ax.plot(x, value, marker, color=color, ms=4)


def performance(root, targets=TARGETS, styles=STYLES):
    fig, axes = panels(targets.values(), list(PLANS.values()), "Deployment", styles)
    for col, target in enumerate(targets):
        runs = defaultdict(lambda: defaultdict(list))
        for row in read(root / target / "seeds.csv"):
            if row["service_pps"] == "all":
                for i, metric in enumerate(("mae50", "cost")):
                    runs[i, row["plan"], row["family"]][row["seed"]].append(float(row[metric]))
        for (i, plan, family), seeds in runs.items():
            values = [fmean(v) for v in seeds.values()]
            mean, sd = fmean(values), stdev(values)
            mark(axes[i, col], family, list(PLANS).index(plan), mean, mean - sd, mean + sd, styles)
        axes[1, col].axhline(1, ls="--", color="0.45", lw=0.8)
    axes[0, 0].set_ylabel("50 ms MAE (packets)")
    axes[1, 0].set_ylabel("Link overhead (%)")
    return fig


def penalties(root, plan, targets=TARGETS):
    rates = [str(r) for r in RATES] + ["all"]
    fig, axes = panels(
        targets.values(), [f"{r:,}" for r in RATES] + ["All"], "Service rate (packets/s)", STYLES
    )
    for col, target in enumerate(targets):
        for row in read(root / target / "penalties.csv"):
            if row["plan"] != plan or row["second"] or row["metric"] == "cost":
                continue
            mark(
                axes[int(row["metric"] == "worst"), col],
                row["first"],
                rates.index(row["service_pps"]),
                float(row["difference"]),
                float(row["lo95"]),
                float(row["hi95"]),
            )
    for ax in axes.flat:
        ax.axhline(0, color="0.35", lw=0.8, zorder=1.6)
    axes[0, 0].set_ylabel("Mean MAE change\n(packets)")
    axes[1, 0].set_ylabel("Worst MAE change\n(packets)")
    return fig


def figures(root, targets=TARGETS):
    yield "performance", performance(root, targets)
    for plan in ("transfer", "calibrated"):
        yield plan, penalties(root, plan, targets)
    if targets == BATCHES:
        for mode in BATCHES:
            yield (
                f"{mode}-size",
                paired(
                    root / mode,
                    columns=(("calibrated", "Cost only"), ("local", "Retuned")),
                    patterns=("batch2", "batch4", "batch8"),
                    labels=("2", "4", "8"),
                    xlabel="Maximum batch size (packets)",
                ),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--batches", action="store_true", help="compare batched workload deployments"
    )
    args = parser.parse_args()
    root = args.root
    targets = BATCHES if args.batches else TARGETS
    for name, fig in figures(root, targets):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
