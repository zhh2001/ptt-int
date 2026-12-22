"""Plot joint error and link overhead gaps from paired single-setting deployments."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_online import STYLES
from experiments.transfer import RATES

NAMES = {"holds": "Controlled", "fanin": "Fan-in", "batches": "Batch"}


def group_labels():
    groups = []
    for workload, label in NAMES.items():
        groups.append((workload, "all", f"{label} mean"))
        groups.extend((workload, str(rate), f"{rate:,}") for rate in RATES)
    groups.append(("all", "all", "Overall mean"))
    return groups


def plot_intervals(ax, groups, scores, styles):
    ax.grid(axis="x", color="0.90", lw=0.5)
    ax.axvline(0, color="0.3", lw=0.75)
    ax.tick_params(axis="y", pad=4)
    for y, (workload, rate, _) in enumerate(groups):
        if rate == "all":
            ax.axhspan(y - 0.5, y + 0.5, color="0.945", zorder=0)
        for i, (contrast, (name, marker, color)) in enumerate(styles.items()):
            r = scores[workload, rate, contrast]
            value, low, high = (float(r[k]) for k in ("difference", "lo95", "hi95"))
            ax.errorbar(
                value,
                y + (i - 0.5) * 0.36,
                xerr=[[value - low], [high - value]],
                fmt=marker,
                color=color,
                ms=3.8 if rate == "all" else 3,
                capsize=1.6,
                elinewidth=0.85,
                capthick=0.75,
                label=name if y == 0 else None,
            )
    ax.margins(x=0.08)


def plot(folder):
    scores = {
        (r["workload"], r["service_pps"], r["metric"], r["contrast"]): r
        for r in read(folder / "summary.csv")
    }
    groups = group_labels()
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 4.4), sharey=True)
    fig.subplots_adjust(left=0.202, right=0.955, top=0.855, bottom=0.115, wspace=0.14)
    axes[0].set_yticks(range(len(groups)), [label for _, _, label in groups])
    fig.text(0.106, 0.875, "Rate (packets/s)", ha="center")
    axes[0].set_ylim(len(groups) - 0.5, -0.5)
    for ax, metric, title, units in zip(
        axes,
        ("joint", "cost"),
        ("(a) Joint MAE", "(b) Link overhead"),
        ("packets", "percentage points"),
        strict=True,
    ):
        ax.set_title(title, fontsize=9)
        ax.set_xlabel(f"Depth − predictive ({units})")
        values = {(w, r, c): row for (w, r, m, c), row in scores.items() if m == metric}
        plot_intervals(ax, groups, values, STYLES)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, handletextpad=0.3)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for ext in ("pdf", "png"):
        fig.savefig(args.directory / f"refined-deployment.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
