"""Show the cost of minimizing pre-crossing error on the frozen T1 test runs."""

import argparse
from pathlib import Path
from statistics import fmean

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont

from analysis.plot_comparison import read_primary

METHODS = {
    "asym": "Predictive, 3 levels",
    "binaryasym": "Tighten at BURST",
    "earlyasym": "Tighten at WATCH",
    "levelasym": "Static depth",
    "directional": "Fixed rise/fall",
    "adaptive": "Predictive, symmetric",
    "delta": "Fixed, symmetric",
}


def plot(root):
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
    labels = {
        row["policy"].split("-")[0]: row["policy"]
        for row in read_primary(root / "comparison.csv", 50)
        if row["budget_pct"] == "1.0"
    }
    methods = {name: label for name, label in METHODS.items() if name in labels}
    if "asym" not in methods:
        raise ValueError("missing asymmetric policy at the 1% tuning cap")
    runs = read_primary(root / "heldout.csv", 50)
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 2.45), sharey=True)
    fig.subplots_adjust(left=0.246, right=0.98, bottom=0.2, top=0.77, wspace=0.22)
    columns = [
        ("mae", "(a) Before crossing", "MAE (packets)"),
        ("falling_mae", "(b) Falling queue", "MAE (packets)"),
        ("overhead_pct", "(c) Link cost", "Overhead (%)"),
    ]
    for ax, (field, title, xlabel) in zip(axes, columns, strict=True):
        ax.set_title(title, fontsize=9)
        ax.set_xlabel(xlabel)
        ax.grid(axis="x", color="0.88", lw=0.55)
        ax.set_axisbelow(True)
        for i, method in enumerate(methods):
            values = [float(r[field]) for r in runs if r["policy"] == labels[method] and r[field]]
            if not values:
                continue
            positions = [
                i + (j - (len(values) - 1) / 2) * 0.42 / len(values) for j in range(len(values))
            ]
            ax.scatter(values, positions, color="#357BB2", alpha=0.65, s=8, lw=0)
            ax.scatter([fmean(values)], [i], marker="D", s=14, color="#17191B", lw=0)
        if field != "overhead_pct":
            ax.set_xlim(left=0)
        ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
    axes[0].set_yticks(range(len(methods)), list(methods.values()))
    axes[0].invert_yaxis()
    fig.legend(
        ["Individual seeds", "Mean"],
        loc="upper center",
        ncol=2,
        frameon=False,
        handletextpad=0.1,
        columnspacing=1.5,
    )
    for suffix in ("pdf", "png"):
        fig.savefig(root / f"ablation.{suffix}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    plot(parser.parse_args().root)
