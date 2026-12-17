"""Plot frozen predictive and static policies on the measured transfer traces."""

import argparse
import csv
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont
from matplotlib.lines import Line2D

from analysis.plot_comparison import read_primary
from analysis.transfer import scaled_window
from experiments.transfer import RATES

STYLES = {
    "gated": ("Predictive", "o", "#11659B", "-"),
    "levelgated": ("Static", "s", "#AD4800", "--"),
}


def canvas():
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
    fig, axes = plt.subplots(1, 3, figsize=(5.5, 2.45))
    fig.subplots_adjust(left=0.085, right=0.985, bottom=0.21, top=0.77, wspace=0.40)
    for ax in axes:
        ax.grid(axis="y", color="0.88", lw=0.55)
        ax.set_axisbelow(True)
    return fig, axes


def transfer(root, rows):
    fig, axes = canvas()
    panels = [
        ("(a) Fixed 50 ms", "mae"),
        ("(b) Scaled window", "mae"),
        ("(c) Link overhead", "overhead_pct"),
    ]
    handles = []
    for name, marker, color, _ in STYLES.values():
        handles.append(
            Line2D([], [], color=color, marker=marker, linestyle="none", label=name, ms=5)
        )
    fig.legend(handles=handles, loc="upper center", ncol=2, frameon=False, handletextpad=0.1)
    for i, rate in enumerate(RATES):
        with (root / str(rate) / "heldout.csv").open(newline="") as stream:
            seeds = list(csv.DictReader(stream))
        for k, (family, (_, marker, color, _)) in enumerate(STYLES.items()):
            (policy,) = (
                r["policy"]
                for r in rows
                if int(r["service_pps"]) == rate
                and r["budget_pct"] == "1.0"
                and r["policy"].startswith(family + "-")
            )
            x = i + (k - 0.5) * 0.32
            for j, (ax, (_, field)) in enumerate(zip(axes, panels, strict=True)):
                ms = scaled_window(rate) if j == 1 else 50
                values = [
                    float(r[field])
                    for r in seeds
                    if int(r["window_ms"]) == ms and r["policy"] == policy and r[field]
                ]
                pos = [
                    x + (a - (len(values) - 1) / 2) * 0.20 / len(values) for a in range(len(values))
                ]
                ax.scatter(
                    pos, values, s=9, facecolor="none", edgecolor=color, marker=marker, lw=0.55
                )
                ax.errorbar(
                    x,
                    fmean(values),
                    yerr=stdev(values),
                    color=color,
                    fmt=marker,
                    ms=4,
                    elinewidth=0.75,
                    capsize=1.5,
                )
    limit = max(ax.get_ylim()[1] for ax in axes[:2])
    for j, (ax, (title, _)) in enumerate(zip(axes, panels, strict=True)):
        ax.set_title(title, fontsize=9)
        ax.set_xlim(-0.5, len(RATES) - 0.5)
        ax.set_xticks(range(len(RATES)), RATES)
        ax.set_xlabel("Service rate (packets/s)")
        if j < 2:
            ax.set_ylim(0, limit)
            ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        else:
            ax.yaxis.set_major_formatter(mpl.ticker.PercentFormatter(xmax=100, decimals=1))
            ax.yaxis.set_major_locator(mpl.ticker.MultipleLocator(0.1))
    axes[0].set_ylabel("MAE (packets)")
    return fig


def tradeoff(rows):
    fig, axes = canvas()
    for ax, rate in zip(axes, RATES, strict=True):
        ax.set_title(f"{rate:,} packets/s", fontsize=9)
        ax.set_xlabel("Link overhead (%)")
        ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(3))
        for family, (name, marker, color, line) in STYLES.items():
            unique = {
                r["policy"]: r
                for r in rows
                if int(r["service_pps"]) == rate and r["policy"].startswith(family + "-")
            }
            points = sorted(unique.values(), key=lambda r: float(r["overhead_pct"]))
            ax.errorbar(
                [float(p["overhead_pct"]) for p in points],
                [float(p["mae_packets"]) for p in points],
                yerr=[float(p["sd_packets"]) for p in points],
                color=color,
                marker=marker,
                lw=0.85,
                elinewidth=0.55,
                capsize=1.25,
                ms=3.5,
                linestyle=line,
                label=name,
            )
    limit = max(ax.get_ylim()[1] for ax in axes)
    low = min(ax.get_xlim()[0] for ax in axes)
    high = max(ax.get_xlim()[1] for ax in axes)
    for ax in axes:
        ax.set_xlim(low, high)
        ax.set_ylim(0, limit)
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
    axes[0].set_ylabel("MAE (packets)")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="upper center", ncol=2, frameon=False)
    return fig


def figures(root):
    rows = [r for r in read_primary(root / "comparison.csv", 50) if r["mix"] == "pooled"]
    yield "transfer", transfer(root, rows)
    yield "tradeoff", tradeoff(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
