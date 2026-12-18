"""Plot paired overhead, window, timing, and rule-swap effects."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import SEGMENTS, STYLES, panels, read
from analysis.plot_horizons import style
from analysis.plot_rate_control import legend
from experiments.transfer import RATES

COLUMNS = {"calibrated": "Whole-run mixture", "single-calibrated": "Single configuration"}
RATES_STR = {str(r): f"{r:,}" for r in RATES} | {"all": "All"}
BATCHES = {"batch2": "2", "batch4": "4", "batch8": "8", "mean": "All"}
WINDOWS = {"mae50": ("50 ms", "o", "#11659B"), "mae50pkt": ("50 departures", "s", "#AD4800")}
COSTS = {
    "upstream": ("Upstream", "o", "#11659B"),
    "before": ("Pre-crossing", "s", "#AD4800"),
    "other": ("Other crossing traffic", "^", "#08765A"),
    "miss": ("No crossing", "D", "#764894"),
}


def mark(ax, row, index, series, key):
    _, marker, color = series[key]
    x = index + (list(series).index(key) - (len(series) - 1) / 2) * 0.18
    ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=1.1)
    ax.plot(x, float(row["difference"]), marker, color=color, ms=4)


def gaps(rows, series, *, costs=False):
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.85), sharey=True)
    fig.subplots_adjust(
        left=0.15, right=0.985, bottom=0.21, top=0.69 if costs else 0.76, wspace=0.12
    )
    legend(fig, series.values())
    labels = BATCHES if costs else RATES_STR
    for col, (plan, title) in enumerate(COLUMNS.items()):
        ax = axes[col]
        ax.set_title(f"({chr(97 + col)}) {title}", fontsize=9)
        ax.set_xticks(range(4), labels.values())
        ax.set_xlim(-0.5, 3.5)
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
        ax.axhline(0, color="0.35", lw=0.8)
        for row in rows:
            if row["plan"] != plan or row["metric"] not in series:
                continue
            if costs and row["service_pps"] != "all" or not costs and row["kind"] != "mean":
                continue
            label = row["kind"] if costs else row["service_pps"]
            mark(ax, row, list(labels).index(label), series, row["metric"])
    axes[0].set_ylabel("Overhead gap\n(percentage points)" if costs else "MAE gap (packets)")
    fig.supxlabel(
        "Maximum batch size (packets)" if costs else "Service rate (packets/s)", fontsize=9, x=0.55
    )
    return fig


def swaps(rows):
    series = {k: STYLES[k] for k in ("gated", "ratelevel")}
    labels = {"quiet": "Swap QUIET limit", "watch": "Swap WATCH trigger"}
    fig, axes = panels(
        labels.values(), list(RATES_STR.values()), "Service rate (packets/s)", series
    )
    for r in rows:
        if r["plan"] in labels and r["metric"] in ("mae50", "cost"):
            ax = axes[int(r["metric"] == "cost"), list(labels).index(r["plan"])]
            mark(ax, r, list(RATES_STR).index(r["service_pps"]), series, r["first"])
    for ax in axes.flat:
        ax.axhline(0, color="0.35", lw=0.8, zorder=1.6)
    axes[0, 0].set_ylabel("MAE change (packets)")
    axes[1, 0].set_ylabel("Overhead change\n(percentage points)")
    return fig


def figures(root):
    rows = read(root / "differences.csv")
    yield "allocation", gaps(rows, COSTS, costs=True)
    yield "windows", gaps(rows, WINDOWS)
    yield "timing", gaps(rows, SEGMENTS)
    yield "swaps", swaps(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
