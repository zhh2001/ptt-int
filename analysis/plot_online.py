"""Plot paired online and fixed-trace gaps from the T1 deployment experiment."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import panels, read
from experiments.online import RATES

WORKLOADS = {"holds": "Controlled queues", "batches": "Random batches"}
STYLES = {
    "deployed": ("Separate deployments", "o", "#11659B"),
    "fixed": ("Fixed-trace replay", "s", "#AD4800"),
}


def gaps(rows, *, windows=False):
    if windows:
        ticks = ("10", "25", "50")
        xlabel = "Pre-crossing window (ms)"
        labels = [f"{r:,} packets/s\nMAE gap (packets)" for r in RATES]
    else:
        ticks = ("500", "2,000", "High − low")
        xlabel = "Service rate (packets/s) and paired change"
        labels = ["50 ms MAE gap\n(packets)", "Overhead gap\n(percentage points)"]
    fig, axes = panels(WORKLOADS.values(), ticks, xlabel, STYLES)
    fig.subplots_adjust(left=0.165)
    for i, label in enumerate(labels):
        axes[i, 0].set_ylabel(label)
        for j, workload in enumerate(WORKLOADS):
            ax = axes[i, j]
            ax.axhline(0, lw=0.7, color="0.35", zorder=1)
            for x, tick in enumerate(ticks):
                if windows:
                    metric, rate = f"mae{tick}", str(RATES[i])
                else:
                    metric = ("mae50", "cost")[i]
                    rate = str(RATES[x]) if x < len(RATES) else "shift"
                for k, (name, (_, marker, color)) in enumerate(STYLES.items()):
                    r = rows[workload, rate, metric, name]
                    y, lo, hi = (
                        float(r[key]) for key in ("difference", "lo95", "hi95")
                    )
                    ax.errorbar(
                        x + (k - 0.5) * 0.22,
                        y,
                        yerr=[[y - lo], [hi - y]],
                        fmt=marker,
                        color=color,
                        ms=3.2,
                        elinewidth=0.9,
                        capsize=2,
                        capthick=0.8,
                    )
    fig.align_ylabels(axes[:, 0])
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    rows = {
        (r["workload"], r.get("service_pps", "shift"), r["metric"], r["contrast"]): r
        for filename in ("summary.csv", "shifts.csv")
        for r in read(root / filename)
    }
    for name in ("deployment", "windows"):
        fig = gaps(rows, windows=name == "windows")
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)


if __name__ == "__main__":
    main()
