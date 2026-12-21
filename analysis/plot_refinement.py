"""Show paired joint reconstruction gaps across nested searches and byte caps."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style


def plot(folder):
    gaps = {
        r["plan"]: r
        for r in read(folder / "differences.csv")
        if r["workload"] == "all" and r["metric"] == "joint"
    }
    caps = sorted(k.split("-")[-1] for k in gaps if k.startswith("full-single-"))
    stages = ("base", "quiet", "watch", "full")
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.55), sharey=True)
    fig.subplots_adjust(left=0.125, bottom=0.21, right=0.98, top=0.766, wspace=0.12)
    axes[0].set_title("(a) Tuning cap of 1%", fontsize=9)
    axes[0].set_ylabel("Depth − predictive (packets)")
    axes[0].set_xticks(range(len(stages)), ["Base", "+Quiet", "+Watch", "+Fall"])
    axes[0].set_xlabel("Cumulative search")
    axes[1].set_title("(b) Full search", fontsize=9)
    axes[1].set_xticks(range(len(caps)), caps)
    axes[1].set_xlabel("Tuning cap (%)")
    for ax, cells in zip(
        axes, ([(s, "1.00") for s in stages], [("full", c) for c in caps]), strict=True
    ):
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="0.9", lw=0.5)
        ax.axhline(0, color="0.25", lw=0.8)
        ax.set_xlim(-0.5, len(cells) - 0.5)
        for mode, label, marker, color, offset in (
            ("cap", "Whole-run mixture", "o", "#11659B", -0.12),
            ("single", "Single setting", "s", "#AD4800", 0.12),
        ):
            rows = [gaps[f"{stage}-{mode}-{cap}"] for stage, cap in cells]
            y = [float(r["difference"]) for r in rows]
            lower = [m - float(r["lo95"]) for m, r in zip(y, rows, strict=True)]
            upper = [float(r["hi95"]) - m for m, r in zip(y, rows, strict=True)]
            ax.errorbar(
                [x + offset for x in range(len(rows))],
                y,
                yerr=[lower, upper],
                fmt=marker,
                color=color,
                ms=3.6,
                capsize=2,
                elinewidth=0.9,
                capthick=0.8,
                label=label,
            )
    axes[0].margins(y=0.1)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, handletextpad=0.2)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for suffix in ("pdf", "png"):
        fig.savefig(args.directory / f"refinement.{suffix}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
