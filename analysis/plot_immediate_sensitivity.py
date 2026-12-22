"""Show how the tuning sample changes fixed-trace gaps for the revised policies."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_refined import group_labels
from analysis.plot_tuning_sensitivity import BLUE, ORANGE

PANELS = {"separate": "(a) Separate", "extra": "(b) Extra", "joint": "(c) Joint"}


def plot(folder):
    scores = {
        (r["workload"], r["service_pps"], r["metric"]): r
        for r in read(folder / "summary.csv")
        if r["mode"] == "both" and r["metric"] in PANELS
    }
    groups = group_labels()
    style()
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 3.62), sharex=True, sharey=True)
    fig.subplots_adjust(left=0.201, right=0.987, bottom=0.132, top=0.825, wspace=0.12)
    axes[0].set_yticks(range(len(groups)), [label for _, _, label in groups])
    axes[0].set_ylim(len(groups) - 0.5, -0.5)
    axes[0].set_xticks([-0.1, 0, 0.1], ["−0.1", "0", "0.1"])
    for ax, (metric, title) in zip(axes, PANELS.items(), strict=True):
        ax.set_title(title, fontsize=9)
        ax.spines["left"].set_visible(False)
        ax.grid(axis="x", lw=0.45, color="0.88")
        ax.axvline(0, lw=0.7, color="0.35")
        for y, (name, rate, _) in enumerate(groups):
            if rate == "all":
                ax.axhspan(y - 0.5, y + 0.5, color="0.94", zorder=0)
            row = scores[name, str(rate), metric]
            lo, mid, hi, base = (
                float(row[k]) for k in ("minimum", "median", "maximum", "original")
            )
            ax.plot([lo, hi], [y + 0.1] * 2, lw=1, marker="|", ms=4, color=BLUE)
            ax.plot(mid, y + 0.1, "o", ms=3.4, color=BLUE)
            ax.plot(base, y - 0.18, "v", ms=3.6, color=ORANGE, mew=0.6)
    fig.legend(
        handles=[
            Line2D(
                [],
                [],
                color=BLUE,
                marker="o",
                ms=3.4,
                lw=1,
                label="Range and median across tuning sets",
            ),
            Line2D(
                [], [], color=ORANGE, ls="", marker="v", ms=3.6, label="Original tuning set"
            ),
        ],
        loc="upper center",
        frameon=False,
        ncol=2,
        handletextpad=0.5,
        columnspacing=1.2,
    )
    fig.text(
        0.54,
        0.018,
        "Per-departure depth − PTT-INT with immediate recovery (packets)",
        ha="center",
    )
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for ext in ("pdf", "png"):
        fig.savefig(args.directory / f"immediate-sensitivity.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
