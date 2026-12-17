"""Show the paired epoch comparison on transfer and confirmation seeds."""

import argparse
import csv
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary
from analysis.plot_transfer import STYLES, tradeoff
from experiments.transfer import RATES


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
    with (root / "selection.csv").open(newline="") as stream:
        chosen = {r["policy"] for r in csv.DictReader(stream) if float(r["budget_pct"]) == 1}
    rows = [
        r
        for r in read_primary(root / "heldout.csv", 50)
        if r["policy"] in chosen and (r["mix"] == "pooled" or r["dataset"] == "confirmation")
    ]
    fig, axes = plt.subplots(2, 2, sharex=True, sharey="row", figsize=(5.5, 3.6))
    fig.subplots_adjust(left=0.11, right=0.98, bottom=0.14, top=0.77, wspace=0.12, hspace=0.18)
    handles = []
    for k, (family, (label, marker, color, _)) in enumerate(STYLES.items()):
        for m, (mode, clock) in enumerate((("fixed", "5 ms"), ("normalized", "scaled"))):
            face = color if m else "white"
            handles.append(
                Line2D(
                    [],
                    [],
                    color=color,
                    marker=marker,
                    linestyle="none",
                    mfc=face,
                    label=f"{label}, {clock}",
                    ms=4.5,
                )
            )
            for col, dataset in enumerate(("transfer", "confirmation")):
                for i, rate in enumerate(RATES):
                    values = [
                        r
                        for r in rows
                        if r["dataset"] == dataset
                        and r["mode"] == mode
                        and r["policy"].startswith(family + "-")
                        and int(r["service_pps"]) == rate
                    ]
                    x = i + (k - 0.5) * 0.36 + (m - 0.5) * 0.15
                    for ax, field in zip(axes[:, col], ("mae", "overhead_pct"), strict=True):
                        samples = [float(r[field]) for r in values if r[field]]
                        ax.errorbar(
                            x,
                            fmean(samples),
                            yerr=stdev(samples),
                            capsize=1.6,
                            color=color,
                            fmt=marker,
                            mfc=face,
                            ms=4,
                            elinewidth=0.8,
                        )
    fig.legend(
        handles=handles,
        loc="upper center",
        ncol=2,
        frameon=False,
        handletextpad=0.15,
        columnspacing=1.3,
        labelspacing=0.15,
    )
    for ax in axes.flat:
        ax.grid(axis="y", color="0.88", lw=0.55)
        ax.set_axisbelow(True)
        ax.set_xlim(-0.5, len(RATES) - 0.5)
        ax.set_xticks(range(len(RATES)), ["500", "1,000", "2,000"])
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
    axes[0, 0].set_ylim(bottom=0)
    axes[0, 0].set_ylabel("MAE (packets)")
    axes[1, 0].set_ylabel("Link overhead (%)")
    for ax, title in zip(
        axes[0], ("(a) Three traffic mixes", "(b) New balanced runs"), strict=True
    ):
        ax.set_title(title, fontsize=9)
    for ax in axes[1]:
        ax.set_xlabel("Service rate (packets/s)")
    return fig


def figures(root):
    yield "epochs", figure(root)
    rows = read_primary(root / "comparison.csv", 50)
    yield "scaled-cost", tradeoff(
        [r for r in rows if r["mix"] == "pooled" and r["mode"] == "normalized"]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
