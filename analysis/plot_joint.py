"""Plot paired MAE differences for joint and separate window selections."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style

SERIES = {
    "joint": ("One jointly tuned history", "o", "#11659B"),
    "separate": ("Separate histories", "s", "#AD4800"),
}
TRAFFIC = {"holds": "Controlled", "fanin": "Fan-in", "batches": "Batches"}


def plot(directory):
    rows = {
        (int(r["short_query_pct"]), r["workload"], r["metric"]): r
        for r in read(directory / "differences.csv")
        if r["plan"].startswith("matched-") and r["metric"] in SERIES
    }
    shares = sorted({share for share, _, _ in rows})
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.55), gridspec_kw={"width_ratios": [1.28, 1]})
    fig.subplots_adjust(left=0.115, right=0.98, top=0.768, bottom=0.2, wspace=0.35)
    for ax in axes:
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="0.9", lw=0.5)
        ax.axhline(0, color="0.28", lw=0.7)
        ax.yaxis.set_major_locator(plt.MaxNLocator(5))
        ax.margins(y=0.12)
    axes[0].set_title("(a) Mean across workloads", fontsize=9)
    axes[0].set_ylabel("Depth − predictive (packets)")
    axes[0].set_xlabel("10 ms queries (%)")
    axes[0].set_xticks(range(0, 101, 20))
    axes[0].set_xlim(-4, 104)
    axes[1].set_title("(b) Equal query weights", fontsize=9)
    axes[1].set_xticks(range(len(TRAFFIC)), TRAFFIC.values())
    axes[1].set_xlim(-0.5, len(TRAFFIC) - 0.5)
    axes[1].set_xlabel("Workload")

    for j, (metric, (label, marker, color)) in enumerate(SERIES.items()):
        for i, ax in enumerate(axes):
            if i == 0:
                xs = shares
                points = [rows[x, "all", metric] for x in xs]
            else:
                xs = [x + (j - 0.5) * 0.26 for x in range(len(TRAFFIC))]
                points = [rows[50, w, metric] for w in TRAFFIC]
            means = [float(p["difference"]) for p in points]
            lower = [m - float(p["lo95"]) for m, p in zip(means, points)]
            upper = [float(p["hi95"]) - m for m, p in zip(means, points)]
            ax.errorbar(
                xs,
                means,
                yerr=[lower, upper],
                color=color,
                marker=marker,
                ms=3.4 if j == 0 else 4.2,
                mfc=color if j == 0 else "none",
                mew=0.85,
                linestyle="none" if i else ("-" if j == 0 else "--"),
                lw=0.85,
                capsize=1.7,
                elinewidth=0.8,
                label=label,
            )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", frameon=False, ncol=2, handletextpad=0.5)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for suffix in ("pdf", "png"):
        fig.savefig(args.directory / f"joint.{suffix}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
