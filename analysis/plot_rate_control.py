"""Plot the effect of using the service rate to set queue-depth triggers."""

import argparse
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary
from analysis.plot_horizons import style
from experiments.transfer import RATES

SETS = (("replay", "(a) Prior test traces"), ("confirmation", "(b) New test traces"))
STYLES = {
    "gated": ("Predictive", "o", "#11659B"),
    "levelgated": ("Fixed depth", "s", "#AD4800"),
    "ratelevel": ("Rate-aware depth", "^", "#08765A"),
    "constrained": ("Rate-aware, tighter cap", "D", "#764894"),
}


def series(row):
    if row["strategy"] == "predictive_cost" and row["policy"].startswith("ratelevel-"):
        return "constrained"
    return row["policy"].split("-")[0]


def legend(fig, styles):
    handles = [
        Line2D([], [], label=label, color=color, marker=marker, ms=4.5, ls="none")
        for label, marker, color in styles
    ]
    fig.legend(
        handles=handles,
        ncol=2 if len(handles) == 4 else len(handles),
        loc="upper center",
        frameon=False,
        handletextpad=0.1,
        columnspacing=1.1,
        labelspacing=0.2,
    )


def primary(root):
    style()
    fig, axes = plt.subplots(2, 2, sharex=True, sharey="row", figsize=(5.5, 3.8))
    fig.subplots_adjust(left=0.11, right=0.98, bottom=0.14, top=0.77, wspace=0.12, hspace=0.18)
    legend(fig, STYLES.values())
    for col, (dataset, title) in enumerate(SETS):
        folder = root / dataset
        seeds = read_primary(folder / "heldout.csv", 50)
        policies = {
            series(r): r["policy"]
            for r in read_primary(folder / "comparison.csv", 50)
            if r["service_pps"] == "all" and float(r["budget_pct"]) == 1
        }
        for j, (family, (_, marker, color)) in enumerate(STYLES.items()):
            for i, rate in enumerate(RATES):
                sample = [
                    r
                    for r in seeds
                    if int(r["service_pps"]) == rate and r["policy"] == policies[family]
                ]
                for ax, field in zip(axes[:, col], ("mae", "overhead_pct"), strict=True):
                    values = [float(r[field]) for r in sample if r[field]]
                    ax.errorbar(
                        i + (j - 1.5) * 0.18,
                        fmean(values),
                        yerr=stdev(values),
                        color=color,
                        fmt=marker,
                        ms=4,
                        capsize=1.6,
                        elinewidth=0.8,
                    )
        axes[0, col].set_title(title, fontsize=9)
        axes[1, col].set_xlabel("Service rate (packets/s)")
        axes[1, col].axhline(1, color="0.45", lw=0.8, ls="--", zorder=1.6)
    for ax in axes.flat:
        ax.set_xlim(-0.5, len(RATES) - 0.5)
        ax.set_xticks(range(len(RATES)), [f"{rate:,}" for rate in RATES])
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="y", color="0.88", lw=0.55)
        ax.set_axisbelow(True)
    axes[0, 0].set_ylim(bottom=0)
    axes[0, 0].set_ylabel("MAE (packets)")
    axes[1, 0].set_ylabel("Link overhead (%)")
    return fig


def effects(root):
    style()
    fig, axes = plt.subplots(1, 2, sharey=True, figsize=(5.5, 2.7))
    fig.subplots_adjust(left=0.13, right=0.98, bottom=0.2, top=0.76, wspace=0.12)
    offsets = {"levelgated": -0.024, "ratelevel": 0, "constrained": 0.024}
    legend(fig, [STYLES[k] for k in offsets])
    for ax, (dataset, title) in zip(axes, SETS, strict=True):
        rows = read_primary(root / dataset / "comparison.csv", 50)
        for row in rows:
            if row["service_pps"] != "all" or not row["diff_vs_ptt"]:
                continue
            family = series(row)
            _, marker, color = STYLES[family]
            x = float(row["budget_pct"]) + offsets[family]
            ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=1)
            ax.plot(x, float(row["diff_vs_ptt"]), marker, color=color, ms=4)
        ax.axhline(0, color="0.4", lw=0.75, zorder=1.6)
        ax.set_title(title, fontsize=9)
        ax.set_xlabel("Tuning cap (%)")
        ax.set_xticks(sorted({float(r["budget_pct"]) for r in rows if r["diff_vs_ptt"]}))
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(5))
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("MAE difference (packets)")
    return fig


def mixes(root):
    styles = {
        "balanced": ("Balanced", "o", "#555555"),
        "growth": ("Growth-heavy", "^", "#11659B"),
        "turns": ("Reversals and oscillations", "s", "#AD4800"),
    }
    style()
    fig, axes = plt.subplots(2, 2, sharex=True, sharey="row", figsize=(5.5, 3.8))
    fig.subplots_adjust(left=0.15, right=0.98, bottom=0.14, top=0.83, wspace=0.12, hspace=0.18)
    legend(fig, styles.values())
    for col, (dataset, title) in enumerate(SETS):
        data = {
            (int(r["service_pps"]), r["mix"], series(r)): r
            for r in read_primary(root / dataset / "comparison.csv", 50)
            if r["mix"] in styles and r["strategy"] == "shared" and float(r["budget_pct"]) == 1
        }
        error, cost = axes[:, col]
        for i, rate in enumerate(RATES):
            for j, (mix, (_, marker, color)) in enumerate(styles.items()):
                x = i + (j - 1) * 0.21
                control = data[rate, mix, "ratelevel"]
                predictor = data[rate, mix, "gated"]
                error.vlines(x, float(control["lo95"]), float(control["hi95"]), color=color, lw=1)
                error.plot(x, float(control["diff_vs_ptt"]), marker, color=color, ms=4)
                delta = float(control["overhead_pct"]) - float(predictor["overhead_pct"])
                cost.plot(x, delta, marker, color=color, ms=4)
        error.set_title(title, fontsize=9)
        cost.set_xlabel("Service rate (packets/s)")
    for ax in axes.flat:
        ax.axhline(0, color="0.4", lw=0.75, zorder=1.6)
        ax.set_xlim(-0.5, len(RATES) - 0.5)
        ax.set_xticks(range(len(RATES)), [f"{rate:,}" for rate in RATES])
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    axes[0, 0].set_ylabel("MAE difference\n(packets)")
    axes[1, 0].set_ylabel("Overhead difference\n(percentage points)")
    return fig


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, plot in (("primary", primary), ("effects", effects), ("mixes", mixes)):
        fig = plot(root)
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
