"""Compare the hybrid trigger with both frozen controls on fresh batch traces."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_bidirectional import BATCHES, mark, performance
from analysis.plot_floor import STYLES, panels, read
from experiments.transfer import RATES

CONTROLS = {f: STYLES[f] for f in ("gated", "ratelevel")}
SAMPLERS = {"hybrid": ("Hybrid", "D", "#AD4800"), **CONTROLS}


def gaps(root, by_rate):
    if by_rate:
        labels = {str(r): f"{r:,}" for r in RATES} | {"all": "All"}
        xlabel = "Service rate (packets/s)"
    else:
        labels = {"batch2": "2", "batch4": "4", "batch8": "8", "mean": "All"}
        xlabel = "Maximum batch size (packets)"
    fig, axes = panels(BATCHES.values(), list(labels.values()), xlabel, CONTROLS)
    for col, mode in enumerate(BATCHES):
        for i, table in enumerate(("differences", "cost_gaps")):
            ax = axes[i, col]
            for row in read(root / mode / f"{table}.csv"):
                if row["plan"] != "calibrated" or row["second"] != "hybrid":
                    continue
                if by_rate:
                    if row["kind"] != "mean":
                        continue
                    label = row["service_pps"]
                else:
                    if row["service_pps"] != "all" or row["kind"] == "worst":
                        continue
                    label = row["kind"]
                mark(
                    ax,
                    row["first"],
                    list(labels).index(label),
                    float(row["difference"]),
                    float(row["lo95"]),
                    float(row["hi95"]),
                    CONTROLS,
                )
            ax.axhline(0, color="0.35", lw=0.8, zorder=1.6)
            ax.axvline(2.5, color="0.75", lw=0.6, ls="--")
    axes[0, 0].set_ylabel("MAE gap (packets)")
    axes[1, 0].set_ylabel("Overhead gap\n(percentage points)")
    fig.suptitle("Control minus hybrid", y=0.913, fontsize=9)
    fig.subplots_adjust(top=0.76)
    return fig


def figures(root):
    yield "performance", performance(root, BATCHES, SAMPLERS)
    yield "rates", gaps(root, True)
    yield "sizes", gaps(root, False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
