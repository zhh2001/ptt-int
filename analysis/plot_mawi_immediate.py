"""Plot paired MAWI replay gaps by service rate and source of the single settings."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_immediate_online import COMPONENTS
from analysis.plot_refined import NAMES
from experiments.transfer import RATES

MARKS = {"joint": ("Joint", "o", "#11659B"), **COMPONENTS}


def interval(ax, y, row, metric, *, label=False):
    name, marker, color = MARKS[metric]
    x, lo, hi = (float(row[k]) for k in ("difference", "lo95", "hi95"))
    ax.errorbar(
        x,
        y,
        xerr=[[x - lo], [hi - x]],
        fmt=marker,
        ms=3.8,
        capsize=1.6,
        color=color,
        elinewidth=0.85,
        capthick=0.75,
        label=name if label else None,
    )


def plot(folder):
    scores = {
        (r["source"], r["service_pps"], r["metric"]): r
        for r in read(folder / "summary.csv")
        if r["study"] == "single"
    }
    style()
    fig, (left, right) = plt.subplots(1, 2, figsize=(5.5, 2.58), width_ratios=(1.3, 1))
    fig.subplots_adjust(left=0.09, right=0.975, top=0.775, bottom=0.185, wspace=0.61)
    for ax in (left, right):
        ax.axvline(0, color="0.35", lw=0.7)
        ax.grid(axis="x", lw=0.5, color="0.90")
        ax.set_ylim(3.5, -0.5)
        ax.axhspan(2.5, 3.5, color="0.945", zorder=0)
        ax.margins(x=0.07)
    left.set_xticks([-0.2, -0.1, 0, 0.1, 0.2])
    left.set_title("(a) MAWI tuning by rate (packets/s)", fontsize=9)
    left.set_yticks(range(4), [*(f"{r:,}" for r in RATES), "Mean"])
    for i, rate in enumerate((*RATES, "all")):
        for j, metric in enumerate(MARKS):
            interval(
                left,
                i + (j - 1) * 0.28,
                scores["mawi", str(rate), metric],
                metric,
                label=i == 0,
            )
    right.set_title("(b) Joint MAE by tuning source", fontsize=9)
    labels = []
    for i, (source, label) in enumerate({**NAMES, "mawi": "MAWI"}.items()):
        interval(right, i, scores[source, "all", "joint"], "joint")
        cost = scores[source, "all", "cost"]
        labels.append(f"{label}\n{float(cost['prompt']):.3f} / {float(cost['instant']):.3f}")
    right.set_yticks(range(4), labels)
    fig.legend(
        loc="upper left",
        bbox_to_anchor=(0.046, 1.01),
        ncol=3,
        handletextpad=0.16,
        handlelength=1.15,
        columnspacing=0.85,
        frameon=False,
    )
    fig.text(0.75, 0.932, "Test overhead (%)    PTT-INT / Depth", ha="center")
    fig.text(
        0.5,
        0.025,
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
        fig.savefig(args.directory / f"mawi-immediate.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
