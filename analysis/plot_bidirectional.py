"""Show absolute performance and paired changes from target-specific tuning."""

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import fmean, stdev

import matplotlib.pyplot as plt

from analysis.plot_floor import STYLES, panels, read
from experiments.transfer import RATES

TARGETS = {"fanin": "Controlled to fan-in", "holds": "Fan-in to controlled"}
PLANS = {"transfer": "Direct", "calibrated": "Cost only", "local": "Retuned"}


def mark(ax, family, index, value, lo, hi):
    _, marker, color = STYLES[family]
    x = index + (list(STYLES).index(family) - 1.5) * 0.18
    ax.vlines(x, lo, hi, color=color, lw=1.1)
    ax.plot(x, value, marker, color=color, ms=4)


def performance(root):
    fig, axes = panels(TARGETS.values(), list(PLANS.values()), "Deployment", STYLES)
    for col, target in enumerate(TARGETS):
        runs = defaultdict(lambda: defaultdict(list))
        for row in read(root / target / "seeds.csv"):
            if row["service_pps"] == "all":
                for i, metric in enumerate(("mae50", "cost")):
                    runs[i, row["plan"], row["family"]][row["seed"]].append(float(row[metric]))
        for (i, plan, family), seeds in runs.items():
            values = [fmean(v) for v in seeds.values()]
            mean, sd = fmean(values), stdev(values)
            mark(axes[i, col], family, list(PLANS).index(plan), mean, mean - sd, mean + sd)
        axes[1, col].axhline(1, ls="--", color="0.45", lw=0.8)
    axes[0, 0].set_ylabel("50 ms MAE (packets)")
    axes[1, 0].set_ylabel("Link overhead (%)")
    return fig


def penalties(root, plan):
    rates = [str(r) for r in RATES] + ["all"]
    fig, axes = panels(
        TARGETS.values(), [f"{r:,}" for r in RATES] + ["All"], "Service rate (packets/s)", STYLES
    )
    for col, target in enumerate(TARGETS):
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


def figures(root):
    yield "performance", performance(root)
    for plan in ("transfer", "calibrated"):
        yield plan, penalties(root, plan)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
