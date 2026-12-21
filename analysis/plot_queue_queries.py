"""Plot paired errors across integer queue-depth thresholds and their MAE contributions."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_joint import TRAFFIC

WORKLOADS = {**TRAFFIC, "all": "Overall"}
STUDIES = {
    "replay": ("Matched replay", "o", "#11659B"),
    "deployed": ("Separate deployments", "s", "#AD4800"),
}


def contribution_plot(directory):
    rows = {
        (r["study"], r["workload"], r["metric"]): r
        for r in read(directory / "contributions.csv")
        if r["window_ms"] == "joint"
    }
    return band_plot(rows, WORKLOADS, STUDIES, (-0.05, 0, 0.05, 0.10))


def mawi_plot(directory):
    rows = {
        (r["study"], r["service_pps"], r["metric"]): r
        for r in read(directory / "summary.csv")
        if r["window_ms"] == "joint"
    }
    labels = {"500": "500", "1000": "1,000", "2000": "2,000", "all": "Overall"}
    studies = {
        "matched": ("Matched mixtures", "o", "#11659B"),
        "single": ("Single settings", "s", "#AD4800"),
    }
    return band_plot(rows, labels, studies, (-0.10, -0.05, 0, 0.05, 0.10))


def band_plot(rows, labels, studies, ticks):
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.08), sharex=True, sharey=True)
    fig.subplots_adjust(left=0.145, right=0.978, top=0.71, bottom=0.24, wspace=0.11)
    axes[0].set_yticks(range(len(labels)), labels.values())
    last = len(labels) - 1
    axes[0].set_ylim(last + 0.5, -0.5)
    for ax, metric, title in zip(
        axes, ("lower", "upper"), ("(a) Thresholds 1–63", "(b) Thresholds 64–95"), strict=True
    ):
        ax.set_title(title, fontsize=9, pad=4)
        ax.axhspan(last - 0.5, last + 0.5, color="0.95")
        ax.axvline(0, color="0.35", lw=0.7)
        ax.set_xticks(ticks, [f"{x:.2f}".replace("-", "−") if x else "0" for x in ticks])
        for i, (study, (name, marker, color)) in enumerate(studies.items()):
            for j, key in enumerate(labels):
                row = rows[study, key, metric]
                x, lo, hi = (float(row[k]) for k in ("difference", "lo95", "hi95"))
                ax.errorbar(
                    x,
                    j + (i - 0.5) * 0.4,
                    xerr=[[x - lo], [hi - x]],
                    fmt=marker,
                    color=color,
                    markerfacecolor="white" if i else color,
                    ms=3.5,
                    capsize=1.8,
                    elinewidth=0.9,
                    label=name if j == 0 else None,
                )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, handletextpad=0.25)
    fig.supxlabel(
        "Contribution to joint MAE, depth minus PTT-INT (packets)", fontsize=9, y=0.012
    )
    return fig


def threshold_plot(directory):
    rows = {
        (r["study"], r["workload"], int(r["threshold"])): r
        for r in read(directory / "summary.csv")
        if r["window_ms"] == "joint" and r["metric"] == "wrong"
    }
    fig, axes = plt.subplots(4, 2, figsize=(5.5, 4.25), sharex=True, sharey="row")
    fig.subplots_adjust(
        left=0.14, right=0.977, bottom=0.095, top=0.94, hspace=0.65, wspace=0.12
    )
    levels = range(1, 96)
    for j, (workload, label) in enumerate(WORKLOADS.items()):
        for i, (study, (_, marker, color)) in enumerate(STUDIES.items()):
            ax = axes[j, i]
            ax.set_title(
                f"({chr(ord('a') + 2 * j + i)}) {label}, {study}",
                fontsize=9,
                pad=3,
            )
            data = [rows[study, workload, t] for t in levels]
            values, low, high = (
                [100 * float(r[k]) for r in data] for k in ("difference", "lo95", "hi95")
            )
            ax.axhline(0, color="0.32", lw=0.65)
            ax.axvline(64, color="0.5", lw=0.65, ls="--")
            ax.fill_between(levels, low, high, color=color, alpha=0.21, lw=0)
            ax.plot(levels, values, color=color, lw=0.87)
            ax.plot(64, values[63], marker, ms=3.6, mfc="white", mec=color)
            ax.set_xticks([1, 16, 32, 48, 64, 80, 95])
            ax.set_xlim(-1, 97)
            ax.margins(y=0.1)
            ax.yaxis.set_major_locator(plt.MaxNLocator(3))
    fig.supylabel(
        "Misclassified departures, depth minus PTT-INT (percentage points)", fontsize=9, x=0.008
    )
    fig.supxlabel("Depth threshold (packets)", fontsize=9, y=0.012)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mawi", action="store_true", help="compare the MAWI service rates")
    args = parser.parse_args()
    style()
    plots = (
        ("query-contributions", contribution_plot),
        ("queue-queries", threshold_plot),
    )
    if args.mawi:
        plots = (("mawi", mawi_plot),)
    for name, plot in plots:
        fig = plot(args.directory)
        for ext in ("pdf", "png"):
            fig.savefig(args.directory / f"{name}.{ext}", dpi=400)
        plt.close(fig)


if __name__ == "__main__":
    main()
