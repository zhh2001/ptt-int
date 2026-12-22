"""Plot deployed and fixed-trace gaps alongside the components of the fixed gap."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_refined import group_labels, plot_intervals

JOINT = {
    "deployed": ("Deployed", "o", "#11659B"),
    "fixed": ("Cross-replay", "s", "#AD4800"),
}
COMPONENTS = {
    "separate": ("Separate", "D", "#654A92"),
    "extra": ("Extra", "^", "#007760"),
}


def plot(folder):
    joint = {
        (r["workload"], r["service_pps"], r["contrast"]): r
        for r in read(folder / "summary.csv")
        if r["metric"] == "joint" and r["contrast"] in JOINT
    }
    parts = {
        (r["workload"], r["service_pps"], r["metric"]): r
        for r in read(folder / "sharing.csv")
        if r["metric"] in COMPONENTS
    }
    groups = group_labels()
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 4.25), sharey=True, sharex=True)
    fig.subplots_adjust(left=0.204, right=0.984, top=0.85, bottom=0.11, wspace=0.11)
    axes[0].set_yticks(range(len(groups)), [label for _, _, label in groups])
    axes[0].set_ylim(len(groups) - 0.5, -0.5)
    fig.text(0.105, 0.88, "Rate (packets/s)", ha="center")
    for ax, title, scores, styles in (
        (axes[0], "(a) Joint MAE", joint, JOINT),
        (axes[1], "(b) Cross-replay components", parts, COMPONENTS),
    ):
        plot_intervals(ax, groups, scores, styles)
        ax.set_title(title, fontsize=9)
        ax.legend(
            loc="lower center",
            bbox_to_anchor=(0.5, 1.062),
            ncol=2,
            frameon=False,
            handlelength=1,
            columnspacing=0.85,
            handletextpad=0.25,
        )
    fig.text(
        0.59,
        0.021,
        "Per-departure depth − PTT-INT with immediate recovery (packets)",
        ha="center",
    )
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fig = plot(args.directory)
    for ext in ("pdf", "png"):
        fig.savefig(args.directory / f"immediate-deployment.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
