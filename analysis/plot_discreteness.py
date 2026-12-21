"""Compare joint error gaps across byte caps and single-setting cost targets."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style


def plot(folder):
    rows = {
        r["plan"]: r
        for r in read(folder / "differences.csv")
        if r["workload"] == "all" and r["metric"] == "joint"
    }
    caps = sorted(k.split("-")[1] for k in rows if k.startswith("cap-"))
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.55), sharey=True)
    fig.subplots_adjust(left=0.113, bottom=0.21, right=0.977, top=0.766, wspace=0.13)
    for ax in axes:
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="0.9", lw=0.5)
        ax.axhline(0, color="0.25", lw=0.8)
        ax.set_xlim(-0.48, 4.48)
    axes[0].set_title("(a) Equal query weights", fontsize=9)
    axes[0].set_ylabel("Depth − predictive (packets)")
    axes[0].set_xticks(range(len(caps)), caps)
    axes[0].set_xlabel("Tuning cap (%)")
    axes[1].set_title("(b) Alternative cost targets", fontsize=9)
    axes[1].set_xticks(range(5), ["Full", "P", "D", "Own", "Single"])
    axes[1].set_xlabel("Cost rule at the 1% cap")

    def mark(ax, x, key, label=None):
        r = rows[key]
        y, lo, hi = (float(r[k]) for k in ("difference", "lo95", "hi95"))
        single = key.startswith("single-")
        ax.errorbar(
            x,
            y,
            yerr=[[y - lo], [hi - y]],
            fmt="s" if single else "o",
            color="#AD4800" if single else "#11659B",
            ms=3.6,
            capsize=2,
            elinewidth=0.9,
            capthick=0.8,
            label=label,
        )

    for x, cap in enumerate(caps):
        mark(axes[0], x - 0.13, f"cap-{cap}", "Whole-run mixture" if x == 0 else None)
        mark(axes[0], x + 0.13, f"single-{cap}", "Single setting" if x == 0 else None)
    for x, key in enumerate(
        ("cap-1.00", "both-gated", "both-ratelevel", "reduced-1.00", "single-1.00")
    ):
        mark(axes[1], x, key)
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
        fig.savefig(args.directory / f"discreteness.{suffix}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
