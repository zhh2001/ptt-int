"""Plot paired static-minus-predictive differences on the T1 stress workloads."""

import argparse
from pathlib import Path
from statistics import fmean

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary
from experiments.stress import KINDS, TRANSFER_CAPS

STYLES = {
    "transfer": ("Transferred", "#11659B", "o"),
    "calibrated": ("Retuned", "#AD4800", "s"),
    "cost_band": ("Matched cost", "#197151", "^"),
}


def paired_rows(root):
    summary = read_primary(root / "comparison.csv", 50)
    for kind in KINDS:
        runs = read_primary(root / kind / "heldout.csv", 50)
        for regime in STYLES:
            matches = [
                r
                for r in summary
                if r["workload"] == kind
                and r["regime"] == regime
                and r["policy"].startswith("levelasym-")
                and (regime != "transfer" or float(r["budget_pct"]) == TRANSFER_CAPS[0])
            ]
            if not matches:
                continue
            (row,) = matches
            by_policy = {
                p: {r["seed"]: r for r in runs if r["policy"] == p}
                for p in (row["policy"], row["reference"])
            }
            fixed = by_policy[row["policy"]]
            predictive = by_policy[row["reference"]]
            differences = {}
            for field in ("mae", "overhead_pct"):
                differences[field] = [
                    float(fixed[s][field]) - float(predictive[s][field])
                    for s in sorted(fixed.keys() & predictive.keys())
                    if fixed[s][field] and predictive[s][field]
                ]
            yield kind, regime, differences, (float(row["lo95"]), float(row["hi95"]))


def figure(root):
    findfont("Times New Roman", fallback_to_default=False)
    mpl.rcParams.update(
        {
            "font.family": "Times New Roman",
            "font.size": 9,
            "pdf.fonttype": 42,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.spines.left": False,
            "axes.linewidth": 0.6,
            "ytick.major.size": 0,
            "xtick.major.size": 3,
        }
    )
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.85), sharey=True)
    fig.subplots_adjust(left=0.16, right=0.98, bottom=0.17, top=0.79, wspace=0.18)
    for ax, title, xlabel in zip(
        axes,
        ("(a) Pre-crossing MAE", "(b) Link overhead"),
        ("Static − predictive (packets)", "Static − predictive (percentage points)"),
        strict=True,
    ):
        ax.set_title(title, fontsize=9)
        ax.set_xlabel(xlabel)
        ax.axvline(0, color="0.35", lw=0.7, ls="--")
        ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="x", color="0.9", lw=0.5)
        ax.set_axisbelow(True)
        ax.margins(x=0.08)
    for kind, regime, diffs, interval in paired_rows(root):
        _, color, marker = STYLES[regime]
        y = KINDS.index(kind) + (list(STYLES).index(regime) - 1) * 0.265
        for ax, field in zip(axes, ("mae", "overhead_pct"), strict=True):
            values = diffs[field]
            jitter = [(i - (len(values) - 1) / 2) * 0.18 / len(values) for i in range(len(values))]
            ax.scatter(
                values,
                [y + offset for offset in jitter],
                s=10,
                marker=marker,
                lw=0.5,
                edgecolor=color,
                facecolor="none",
                alpha=0.65,
            )
            if field == "mae":
                ax.hlines(y, *interval, lw=1.2, color=color)
            ax.scatter(fmean(values), y, marker=marker, s=22, lw=0, color=color, zorder=3)
    axes[0].set_yticks(range(len(KINDS)), [kind.capitalize() for kind in KINDS])
    axes[0].set_ylim(len(KINDS) - 0.5, -0.5)
    handles = [
        Line2D([], [], marker=marker, color=color, linestyle="none", label=label, ms=5)
        for label, color, marker in STYLES.values()
    ]
    fig.legend(handles=handles, loc="upper center", ncol=3, frameon=False, handletextpad=0.1)
    return fig


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    fig = figure(root)
    for ext in ("pdf", "png"):
        fig.savefig(root / f"stress.{ext}", dpi=400)
    plt.close(fig)
