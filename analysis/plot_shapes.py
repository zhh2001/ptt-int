"""Plot paired reconstruction and overhead gaps for the controlled shape experiment."""

import argparse
import csv
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt

from analysis.plot_comparison import read_primary
from analysis.plot_horizons import style
from analysis.plot_rate_control import legend
from experiments.shapes import RATES, SLOPES

MODES = {
    "shared": ("Shared settings", "s", "#555555"),
    "matched": ("Matched in tuning", "o", "#11659B"),
    "calibrated": ("Cost recalibrated", "^", "#AD4800"),
}
TURNS = {
    "0": ("Flat", "o", "#11659B"),
    "1": ("One reversal", "s", "#AD4800"),
    "3": ("Three reversals", "^", "#08765A"),
}


def panels(titles, styles, ticks, xlabel):
    style()
    fig, axes = plt.subplots(2, 3, sharex=True, sharey="row", figsize=(5.5, 3.75))
    fig.subplots_adjust(left=0.15, right=0.985, bottom=0.15, top=0.83, wspace=0.12, hspace=0.18)
    legend(fig, styles.values())
    for col, title in enumerate(titles):
        axes[0, col].set_title(f"({chr(97 + col)}) {title}", fontsize=9)
    for ax in axes.flat:
        ax.set_xticks(range(len(ticks)), ticks)
        ax.set_xlim(-0.5, len(ticks) - 0.5)
        ax.axhline(0, color="0.35", lw=0.75, zorder=1.6)
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    axes[0, 0].set_ylabel("MAE difference\n(packets)")
    axes[1, 0].set_ylabel("Overhead difference\n(percentage points)")
    fig.supxlabel(xlabel, fontsize=9, x=0.57)
    return fig, axes


def draw(axes, x, row, styles, key, fields=("diff_mae", "diff_cost_pct")):
    _, marker, color = styles[key]
    x += (list(styles).index(key) - 1) * 0.19
    for ax, field in zip(axes, fields, strict=True):
        ax.vlines(x, float(row[field + "_lo95"]), float(row[field + "_hi95"]), color=color, lw=0.95)
        ax.plot(x, float(row[field]), marker, color=color, ms=3.8)


def transfer(root):
    fig, axes = panels(
        ("Mixed, set 1", "Mixed, set 2", "Controlled"),
        MODES,
        ("500", "1k", "2k", "All"),
        "Service rate (packets/s)",
    )
    rates = [str(rate) for rate in RATES] + ["all"]
    for col, folder in enumerate(("budgets", "controls", "shapes")):
        for row in read_primary(root / folder / "comparison.csv", 50):
            if row["mode"] == "calibrated" or float(row["budget_pct"]) == 1:
                draw(axes[:, col], rates.index(row["service_pps"]), row, MODES, row["mode"])
    return fig


def shapes(root, mode):
    fig, axes = panels(
        [f"{rate:,} packets/s" for rate in RATES],
        TURNS,
        [str(s) for s in SLOPES],
        "Offered net growth (packets per service interval)",
    )
    for row in read_primary(root / "shapes" / "cells.csv", 50):
        if row["mode"] != mode or (mode != "calibrated" and float(row["budget_pct"]) != 1):
            continue
        col = RATES.index(int(row["service_pps"])) if row["service_pps"] != "all" else None
        if col is not None:
            draw(axes[:, col], SLOPES.index(float(row["slope"])), row, TURNS, row["turns"])
    return fig


def windows(root):
    style()
    fig, axes = plt.subplots(1, 3, sharey=True, figsize=(5.5, 2.55))
    fig.subplots_adjust(left=0.135, right=0.98, bottom=0.23, top=0.75, wspace=0.13)
    legend(fig, MODES.values())
    spans = (10, 25, 50)
    for i, rate in enumerate(RATES):
        ax = axes[i]
        ax.set_title(f"({chr(97 + i)}) {rate:,} packets/s", fontsize=9)
        ax.set_xticks(range(len(spans)), spans)
        ax.set_xlim(-0.5, len(spans) - 0.5)
        ax.axhline(0, color="0.35", lw=0.75, zorder=1.6)
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    with (root / "shapes" / "comparison.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["service_pps"] == "all" or row["budget_pct"] not in ("1.0", ""):
                continue
            ax = axes[RATES.index(int(row["service_pps"]))]
            draw([ax], spans.index(int(row["window_ms"])), row, MODES, row["mode"], ("diff_mae",))
    axes[0].set_ylabel("MAE difference (packets)")
    fig.supxlabel("Pre-crossing window (ms)", fontsize=9, x=0.56)
    return fig


def figures(root):
    yield "transfer", transfer(root)
    yield "windows", windows(root)
    for mode in ("matched", "calibrated"):
        yield mode, shapes(root, mode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
