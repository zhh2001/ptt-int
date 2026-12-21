"""Compare frozen MAWI policy gaps and their paired response to faster replay."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style

SERIES = {
    "fast": ("Fast", "o", "#11659B"),
    "reference": ("Reference", "s", "#AD4800"),
    "slow": ("Slow", "^", "#08765A"),
    "fast-slow": ("Fast minus slow", "D", "#443757"),
}
RATES = {"500": "500", "1000": "1,000", "2000": "2,000", "all": "Overall"}


def speed_plot(directory):
    rows = {
        (r["metric"], r["speed"], r["service_pps"]): r
        for r in read(directory / "summary.csv")
        if r["study"] == "matched" and r["window_ms"] == "joint"
    }
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 3.10), sharex=True, sharey=True)
    fig.subplots_adjust(left=0.13, right=0.98, top=0.81, bottom=0.17, wspace=0.11)
    axes[0].set_yticks(range(4), RATES.values())
    axes[0].set_ylim(3.52, -0.52)
    for ax, metric, title in zip(
        axes, ("upper", "mae"), ("(a) Thresholds 64–95", "(b) All thresholds"), strict=True
    ):
        ax.set_title(title, fontsize=9, pad=4)
        ax.axhspan(2.5, 3.5, color="0.94")
        ax.axvline(0, color="0.36", lw=0.7)
        for j, rate in enumerate(RATES):
            for i, (speed, (label, marker, color)) in enumerate(SERIES.items()):
                row = rows[metric, speed, rate]
                x, lo, hi = (float(row[k]) for k in ("difference", "lo95", "hi95"))
                y = j + (i - 1.5) * 0.22
                ax.errorbar(
                    x,
                    y,
                    xerr=[[x - lo], [hi - x]],
                    fmt=marker,
                    color=color,
                    markerfacecolor="white" if i in (1, 2) else color,
                    ms=3.6,
                    capsize=1.5,
                    elinewidth=0.85,
                    label=label if j == 0 else None,
                )
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="upper center",
        ncol=4,
        frameon=False,
        handletextpad=0.2,
        columnspacing=1.15,
    )
    fig.supxlabel("Joint MAE gap, depth minus PTT-INT (packets)", fontsize=9, y=0.008)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    style()
    fig = speed_plot(args.directory)
    for ext in ("pdf", "png"):
        fig.savefig(args.directory / f"mawi-speed.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
