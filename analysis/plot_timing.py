"""Compare nested window MAE gaps with additive contributions to the 50 ms gap."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style

SERIES = {
    "holds": ("Controlled queues", "s", "#88489B"),
    "fanin": ("UDP fan-in", "^", "#0B7467"),
    "batches": ("Random batches", "o", "#C05909"),
    "all": ("Equal-weight mean", "D", "#192E46"),
}
WINDOWS = ("50ms", "mae25", "mae10")
SEGMENTS = ("first25", "next15", "last10")


def intervals(baselines, variation):
    """Keep the 1% mixture and the original paired intervals in both panels."""
    rows = {
        (r["workload"], r["segment"]): r
        for r in read(variation / "intervals.csv")
        if r["mode"] == "mixture"
        and r["service_pps"] == "all"
        and r["segment"] in ("50ms", *SEGMENTS)
    }
    for r in read(baselines / "differences.csv"):
        if (
            r["plan"] == "mixture-1.00"
            and r["family"] == "ratelevel"
            and r["metric"] in WINDOWS[1:]
        ):
            rows[r["workload"], r["metric"]] = r
    return rows


def plot(rows):
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.7))
    fig.subplots_adjust(left=0.105, bottom=0.2, top=0.775, right=0.976, wspace=0.32)
    panels = [
        (WINDOWS, ("50", "25", "10"), "(a) Window MAE gap", "Window length (ms)"),
        (
            SEGMENTS,
            ("50–25", "25–10", "10–0"),
            "(b) Contribution to 50 ms gap",
            "Time before crossing (ms)",
        ),
    ]
    for ax, (keys, labels, title, xlabel) in zip(axes, panels, strict=True):
        ax.set_title(title, fontsize=9)
        ax.set_xticks(range(3), labels)
        ax.set_xlim(-0.52, 2.52)
        ax.set_xlabel(xlabel)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="0.90", lw=0.5)
        ax.axhline(0, color="0.25", lw=0.8)
        for j, (family, (label, marker, color)) in enumerate(SERIES.items()):
            for i, key in enumerate(keys):
                r = rows[family, key]
                y, lo, hi = (float(r[k]) for k in ("difference", "lo95", "hi95"))
                ax.errorbar(
                    i + 0.19 * (j - 1.5),
                    y,
                    yerr=[[y - lo], [hi - y]],
                    fmt=marker,
                    color=color,
                    ms=3.15,
                    capsize=1.8,
                    capthick=0.8,
                    elinewidth=0.9,
                    label=label if i == 0 else None,
                )
        ax.margins(y=0.1)
    axes[1].yaxis.set_major_locator(plt.MaxNLocator(5))
    axes[0].set_ylabel("Depth − predictive (packets)")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(
        handles,
        labels,
        loc="upper center",
        ncol=4,
        frameon=False,
        handlelength=1,
        handletextpad=0.25,
        columnspacing=0.75,
    )
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", type=Path)
    parser.add_argument("variation", type=Path)
    args = parser.parse_args()
    fig = plot(intervals(args.baselines, args.variation))
    for ext in ("pdf", "png"):
        fig.savefig(args.variation / f"timing.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
