"""Plot frozen cross-rate and rate-specific samplers on independent test seeds."""

import argparse
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary
from analysis.plot_horizons import style
from analysis.plot_transfer import STYLES, tradeoff
from experiments.transfer import RATES

STRATEGIES = {
    "shared": ("Shared", "o", "#08765A"),
    "per_rate": ("Rate-specific", "s", "#764894"),
}


def primary(root, rows):
    """Show the achieved error and cost of sharing the 1% selections."""
    style()
    seeds = read_primary(root / "heldout.csv", 50)
    settings = {
        (int(r["service_pps"]), r["strategy"], r["policy"].split("-")[0]): r["policy"]
        for r in rows
        if float(r["budget_pct"]) == 1
    }
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.95))
    fig.subplots_adjust(left=0.095, right=0.98, bottom=0.18, top=0.70, wspace=0.31)
    handles = []
    for j, (family, (trigger, marker, color, _)) in enumerate(STYLES.items()):
        for k, (strategy, (label, _, _)) in enumerate(STRATEGIES.items()):
            face = "white" if k else color
            handles.append(
                Line2D(
                    [],
                    [],
                    label=f"{trigger}, {label.lower()}",
                    color=color,
                    marker=marker,
                    mfc=face,
                    ms=4.5,
                    ls="none",
                )
            )
            for i, rate in enumerate(RATES):
                policy = settings[rate, strategy, family]
                sample = [
                    r for r in seeds if int(r["service_pps"]) == rate and r["policy"] == policy
                ]
                x = i + (j - 0.5) * 0.16 + (k - 0.5) * 0.4
                for ax, field in zip(axes, ("mae", "overhead_pct"), strict=True):
                    values = [float(r[field]) for r in sample if r[field]]
                    ax.errorbar(
                        x,
                        fmean(values),
                        yerr=stdev(values),
                        color=color,
                        mfc=face,
                        fmt=marker,
                        ms=4,
                        capsize=1.5,
                        elinewidth=0.8,
                    )
    for ax, title, ylabel in zip(
        axes,
        ("(a) Pre-crossing error", "(b) Link cost"),
        ("MAE (packets)", "Overhead (%)"),
        strict=True,
    ):
        ax.set_title(title, fontsize=9)
        ax.set_xlim(-0.5, len(RATES) - 0.5)
        ax.set_xticks(range(len(RATES)), [f"{rate:,}" for rate in RATES])
        ax.set_xlabel("Service rate (packets/s)")
        ax.set_ylabel(ylabel)
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="y", color="0.88", lw=0.5)
        ax.set_axisbelow(True)
    axes[0].set_ylim(bottom=0)
    axes[1].axhline(1, color="0.4", ls="--", lw=0.8, zorder=1.6)
    fig.legend(
        handles=handles,
        ncol=2,
        loc="upper center",
        frameon=False,
        handletextpad=0.1,
        columnspacing=1.3,
        labelspacing=0.2,
    )
    return fig


def effects(rows):
    """Show static minus predictive errors at all feasible tuning caps."""
    style()
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 2.7), sharey=True)
    fig.subplots_adjust(left=0.11, right=0.98, bottom=0.2, top=0.76, wspace=0.16)
    handles = []
    for j, (strategy, (label, marker, color)) in enumerate(STRATEGIES.items()):
        handles.append(Line2D([], [], label=label, color=color, marker=marker, ms=4, ls="none"))
        for ax, rate in zip(axes, RATES, strict=True):
            for row in rows:
                if (
                    row["strategy"] != strategy
                    or int(row["service_pps"]) != rate
                    or not row["diff_vs_ptt"]
                ):
                    continue
                x = float(row["budget_pct"]) + (j - 0.5) * 0.032
                ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=0.8)
                ax.plot(x, float(row["diff_vs_ptt"]), marker, ms=3.7, color=color)
    for ax, rate in zip(axes, RATES, strict=True):
        ax.set_title(f"{rate:,} packets/s", fontsize=9)
        ax.axhline(0, color="0.35", lw=0.8, zorder=0)
        ax.set_xticks([0.6, 0.8, 1, 1.2])
        ax.set_xlim(0.55, 1.25)
        ax.set_xlabel("Tuning cap (%)")
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(5))
        ax.grid(axis="y", color="0.88", lw=0.5)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("MAE difference (packets)")
    fig.legend(handles=handles, ncol=2, loc="upper center", frameon=False, handletextpad=0.1)
    return fig


def figures(root):
    rows = [
        r
        for r in read_primary(root / "comparison.csv", 50)
        if r["mix"] == "pooled" and r["service_pps"] != "all"
    ]
    yield "primary", primary(root, rows)
    yield "budget-effects", effects(rows)
    for strategy in STRATEGIES:
        yield strategy, tradeoff([r for r in rows if r["strategy"] == strategy])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
