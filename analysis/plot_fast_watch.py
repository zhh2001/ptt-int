"""Plot paired changes in queue reconstruction and reporting cost for fast WATCH."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_bidirectional import BATCHES, mark
from analysis.plot_floor import STYLES, panels, read

CONTROLS = {k: STYLES[k] for k in ("gated", "ratelevel")}
WORKLOADS = {"holds": "Queues", "fanin": "Fan-in", "batches": "Batches", "all": "All"}


def gaps(rows, fields, styles, title):
    fig, axes = panels(BATCHES.values(), list(WORKLOADS.values()), "Workload", styles)
    for col, mode in enumerate(BATCHES):
        for row in rows:
            if row["plan"] != mode + "-1.00" or row["metric"] not in fields:
                continue
            mark(
                axes[list(fields).index(row["metric"]), col],
                row["family"],
                list(WORKLOADS).index(row["workload"]),
                float(row["difference"]),
                float(row["lo95"]),
                float(row["hi95"]),
                styles,
            )
    for ax in axes.flat:
        ax.axhline(0, color="0.35", lw=0.75, zorder=1.5)
        ax.axvline(2.5, color="0.75", lw=0.6, ls="--")
    for ax, label in zip(axes[:, 0], fields.values(), strict=True):
        ax.set_ylabel(label)
    fig.suptitle(title, y=0.915, fontsize=9)
    fig.subplots_adjust(top=0.76)
    return fig


def figures(root):
    rows = read(root / "differences.csv")
    yield (
        "performance",
        gaps(
            rows,
            {
                "mae50": "50 ms MAE gap\n(packets)",
                "cost": "Overhead gap\n(percentage points)",
            },
            CONTROLS,
            "Control minus fast WATCH",
        ),
    )
    yield (
        "timing",
        gaps(
            rows,
            {
                "early_under": "Early underestimation\ngap (packets)",
                "mae10": "10 ms MAE gap\n(packets)",
            },
            CONTROLS,
            "Control minus fast WATCH",
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
