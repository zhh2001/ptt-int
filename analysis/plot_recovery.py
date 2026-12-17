"""Show the shared-budget tradeoff and paired 1% T1 errors."""

import argparse
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont

from analysis.plot_comparison import read_primary
from experiments.stress import KINDS


def figure(root):
    findfont("Times New Roman", fallback_to_default=False)
    mpl.rcParams.update(
        {
            "font.family": "Times New Roman",
            "font.size": 9,
            "pdf.fonttype": 42,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.linewidth": 0.6,
            "ytick.major.size": 3,
            "xtick.major.size": 3,
        }
    )
    rows = read_primary(root / "comparison.csv", 50)
    pooled = [r for r in rows if r["workload"] == "pooled"]
    fig, (left, right) = plt.subplots(1, 2, figsize=(5.5, 2.45))
    fig.subplots_adjust(left=0.084, right=0.97, bottom=0.21, top=0.82, wspace=0.64)
    left.set_title("(a) Shared settings", fontsize=9)
    left.set_xlabel("Link overhead (%)")
    left.set_ylabel("MAE (packets)")
    styles = [
        ("gated", "Predictive", "o", "#11659B", "-"),
        ("levelgated", "Static", "s", "#AD4800", "--"),
    ]
    for family, label, marker, color, line in styles:
        unique = {r["policy"]: r for r in pooled if r["policy"].startswith(family + "-")}
        points = sorted(unique.values(), key=lambda r: float(r["overhead_pct"]))
        left.errorbar(
            [float(p["overhead_pct"]) for p in points],
            [float(p["mae_packets"]) for p in points],
            yerr=[float(p["sd_packets"]) for p in points],
            color=color,
            marker=marker,
            markersize=3.5,
            lw=0.9,
            elinewidth=0.65,
            linestyle=line,
            capsize=1.5,
            label=label,
        )
    left.set_ylim(bottom=0)
    left.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
    left.legend(loc="upper right", frameon=False, handlelength=1.5, borderaxespad=0.1)
    right.set_title("(b) At the 1% tuning cap", fontsize=9)
    right.set_xlabel("Static − predictive MAE (packets)")
    right.axvline(0, color="0.35", lw=0.7, ls="--")
    right.spines["left"].set_visible(False)
    right.tick_params(axis="y", length=0)
    right.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
    groups = (*KINDS, "pooled")
    for i, kind in enumerate(groups):
        (row,) = (
            r
            for r in rows
            if r["workload"] == kind
            and r["budget_pct"] == "1.0"
            and r["policy"].startswith("levelgated-")
        )
        runs = read_primary((root if kind == "pooled" else root / kind) / "heldout.csv", 50)
        values = {(r["seed"], r["policy"]): float(r["mae"]) for r in runs if r["mae"]}
        diffs = [
            value - values[s, row["reference"]]
            for (s, p), value in values.items()
            if p == row["policy"] and (s, row["reference"]) in values
        ]
        positions = [i + (j - (len(diffs) - 1) / 2) * 0.46 / len(diffs) for j in range(len(diffs))]
        right.scatter(diffs, positions, edgecolor="#486675", facecolor="none", lw=0.6, s=12)
        right.hlines(i, float(row["lo95"]), float(row["hi95"]), color="0.1", lw=1.1)
        right.scatter(float(row["diff_vs_ptt"]), i, color="0.1", marker="D", s=15, zorder=3)
    right.set_yticks(range(len(groups)), [kind.capitalize() for kind in groups])
    right.set_ylim(len(groups) - 0.5, -0.5)
    for ax in (left, right):
        ax.grid(axis="x", lw=0.5, color="0.88")
        ax.set_axisbelow(True)
    return fig


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    fig = figure(root)
    for ext in ("pdf", "png"):
        fig.savefig(root / f"recovery.{ext}", dpi=400)
    plt.close(fig)
