"""Plot changes in the paired error gap over alternative three-seed tuning sets."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_joint import TRAFFIC

PANELS = {"separate": "(a) Separate", "joint": "(b) Joint", "extra": "(c) Extra"}
MODES = {"matched": "Matched", "cap": "Capped", "single": "Single"}
BLUE = "#11659B"
ORANGE = "#AD4800"


def plot(directory):
    rows = {
        (r["metric"], r["workload"], r["mode"]): r
        for r in read(directory / "summary.csv")
        if r["service_pps"] == "all" and r["metric"] in PANELS
    }
    style()
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 3.4), sharey=True, sharex=True)
    fig.subplots_adjust(left=0.238, right=0.974, top=0.815, bottom=0.15, wspace=0.12)
    families = {**TRAFFIC, "all": "Overall"}
    for ax, (metric, title) in zip(axes, PANELS.items(), strict=True):
        ax.set_title(title, fontsize=9, pad=4)
        ax.axvline(0, color="0.4", lw=0.7)
        ax.spines["left"].set_visible(False)
        ax.margins(x=0.045)
        ax.set_xticks([-0.1, 0, 0.1], ["−0.1", "0", "0.1"])
        ax.set_ylim(11.6, -0.6)
        ax.set_yticks(range(12), list(MODES.values()) * len(families))
        for i, (workload, label) in enumerate(families.items()):
            if i:
                ax.axhline(3 * i - 0.5, color="0.82", lw=0.6)
            if ax == axes[0]:
                ax.text(
                    -0.97, 3 * i + 1, label, transform=ax.get_yaxis_transform(), va="center"
                )
            for j, mode in enumerate(MODES):
                r = rows[metric, workload, mode]
                y = 3 * i + j
                lo, mid, hi, original = (
                    float(r[k]) for k in ("minimum", "median", "maximum", "original")
                )
                ax.plot([lo, hi], [y, y], color=BLUE, lw=1.1, marker="|", ms=4)
                ax.plot(mid, y, "o", ms=3.2, color=BLUE)
                ax.plot(original, y - 0.23, "v", ms=3.6, color=ORANGE, mew=0.6)
    fig.supxlabel("Depth minus PTT-INT (packets)", fontsize=9, y=0.012)
    fig.legend(
        handles=[
            Line2D(
                [],
                [],
                color=BLUE,
                lw=1.1,
                marker="o",
                ms=3.2,
                label="Range and median across tuning sets",
            ),
            Line2D(
                [], [], color=ORANGE, ls="", marker="v", ms=3.6, label="Original tuning set"
            ),
        ],
        loc="upper center",
        ncol=2,
        frameon=False,
        handletextpad=0.5,
        columnspacing=1.2,
    )
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for suffix in ("pdf", "png"):
        fig.savefig(args.directory / f"tuning-sensitivity.{suffix}", dpi=400)


if __name__ == "__main__":
    main()
