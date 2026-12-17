"""Plot the measured error, byte cost, and paired effects of the T1 horizon variants."""

import argparse
import csv
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary

LABELS = {
    "original": "Original",
    "far": "Far only",
    "near": "Near only",
    "both": "Both",
    "static": "Static",
    "fixed": "Pred. (5 ms)",
    "static-fixed": "Static (5 ms)",
}
SETS = {
    "transfer": ("Transfer", "o", "#11659B"),
    "confirmation": ("Confirmation", "s", "#AD4800"),
}


def style():
    findfont("Times New Roman", fallback_to_default=False)
    mpl.rcParams.update(
        {
            "font.family": "Times New Roman",
            "font.size": 9,
            "pdf.fonttype": 42,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.linewidth": 0.6,
            "ytick.major.size": 0,
            "xtick.major.size": 3,
        }
    )


def figure(root):
    style()
    rows = [r for r in read_primary(root / "heldout.csv", 50) if r["mix"] == "pooled"]
    summary = {
        (r["dataset"], r["mode"]): r
        for r in read_primary(root / "comparison.csv", 50)
        if r["mix"] == "pooled"
    }
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 2.95), sharey=True)
    fig.subplots_adjust(left=0.16, right=0.978, bottom=0.18, top=0.77, wspace=0.22)
    handles = []
    for j, (dataset, (label, marker, color)) in enumerate(SETS.items()):
        handles.append(
            Line2D([], [], label=label, marker=marker, color=color, ms=4, linestyle="none")
        )
        for i, mode in enumerate(LABELS):
            y = i + (j - 0.5) * 0.29
            points = [r for r in rows if r["mode"] == mode and r["dataset"] == dataset]
            for ax, field in zip(axes[:2], ("mae", "overhead_pct"), strict=True):
                values = [float(r[field]) for r in points if r[field]]
                ax.errorbar(
                    fmean(values),
                    y,
                    xerr=stdev(values),
                    fmt=marker,
                    color=color,
                    capsize=1.5,
                    ms=3.5,
                    elinewidth=0.8,
                )
            row = summary[dataset, mode]
            if mode != row["reference"]:
                axes[2].hlines(y, float(row["lo95"]), float(row["hi95"]), color=color, lw=1)
                axes[2].plot(float(row["diff_vs_primary"]), y, marker, color=color, ms=3.5)
    fig.legend(handles=handles, ncol=2, loc="upper center", frameon=False, handletextpad=0.1)
    axes[0].set_yticks(range(len(LABELS)), LABELS.values())
    axes[0].set_ylim(len(LABELS) - 0.5, -0.5)
    axes[2].axvline(0, color="0.35", lw=0.7, ls="--", zorder=0)
    for ax, title, xlabel in zip(
        axes,
        ("(a) Error", "(b) Link cost", "(c) Paired effect"),
        ("MAE (packets)", "Overhead (%)", "MAE − far only"),
        strict=True,
    ):
        ax.set_title(title, fontsize=9)
        ax.set_xlabel(xlabel)
        ax.grid(axis="x", color="0.9", lw=0.5)
        ax.set_axisbelow(True)
        ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(3))
        ax.axhline(4.5, lw=0.6, color="0.75")
    return fig


def mechanism(root):
    style()
    with (root / "lead-shifts.csv").open(newline="") as stream:
        shifts = list(csv.DictReader(stream))
    with (root / "segment-means.csv").open(newline="") as stream:
        parts = {
            (r["dataset"], r["seed"], r["mode"]): r
            for r in csv.DictReader(stream)
            if r["mix"] == "pooled"
        }
    fig, (left, right) = plt.subplots(1, 2, figsize=(5.5, 2.55))
    fig.subplots_adjust(left=0.095, right=0.985, bottom=0.2, top=0.76, wspace=0.36)
    for j, (dataset, (label, marker, color)) in enumerate(SETS.items()):
        xs = sorted(
            float(r["elevated_sample_lead_us"]) / 1000
            for r in shifts
            if r["dataset"] == dataset and r["elevated_sample_lead_us"]
        )
        left.step(
            [xs[0], *xs],
            [i / len(xs) for i in range(len(xs) + 1)],
            where="post",
            color=color,
            ls="--" if j else "-",
            lw=1.2,
            label=label,
        )
        for k, field in enumerate(("early_contribution", "late_contribution")):
            values = [
                float(row[field]) - float(parts[ds, seed, "far"][field])
                for (ds, seed, mode), row in parts.items()
                if ds == dataset and mode == "original"
            ]
            x = k + (j - 0.5) * 0.32
            positions = [x + 0.21 * ((a + 0.5) / len(values) - 0.5) for a in range(len(values))]
            right.scatter(
                positions, values, s=11, facecolor="none", edgecolor=color, marker=marker, lw=0.65
            )
            right.plot(x, fmean(values), marker, color=color, ms=5)
    left.set_title("(a) First elevated record", fontsize=9)
    left.set_xlabel("Increase in lead time (ms)")
    left.set_ylabel("Fraction of crossings")
    left.set_ylim(0, 1.04)
    left.set_xlim(left=min(0, left.dataLim.xmin))
    left.xaxis.set_major_locator(mpl.ticker.MaxNLocator(5))
    right.set_title("(b) Error reduction", fontsize=9)
    right.set_ylabel("MAE reduction (packets)")
    right.set_xticks([0, 1], ["First 25 ms", "Last 25 ms"])
    right.set_xlim(-0.48, 1.48)
    right.set_xlabel("Pre-crossing interval")
    right.axhline(0, color="0.5", lw=0.6)
    for ax in (left, right):
        ax.grid(axis="y", color="0.88", lw=0.55)
        ax.set_axisbelow(True)
    legend = fig.legend(*left.get_legend_handles_labels(), loc="upper center", ncol=2, frameon=False)
    for handle, (_, marker, _) in zip(legend.get_lines(), SETS.values(), strict=True):
        handle.set_marker(marker)
        handle.set_markersize(4)
    return fig


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, plot in (("horizons", figure), ("mechanism", mechanism)):
        fig = plot(root)
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
