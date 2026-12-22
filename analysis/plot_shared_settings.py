"""Plot joint error gaps and paired changes when settings span traffic families."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style
from analysis.plot_refined import NAMES

TARGETS = {**NAMES, "all": "Mean", "mawi": "MAWI"}
MODES = {
    "local": ("Local", "o", "#555555"),
    "shared": ("Pooled", "s", "#11659B"),
    "heldout": ("Held out", "^", "#AD4800"),
}
WINDOWS = {"mae50": ("50 ms", "o", "#11659B"), "mae10": ("10 ms", "D", "#AD4800")}


def interval(ax, row, position, mark, *, change=False, legend=False):
    name, marker, color = mark
    prefix = "change_" if change else ""
    x, lo, hi = (float(row[prefix + k]) for k in ("difference", "lo95", "hi95"))
    ax.errorbar(
        x,
        position,
        xerr=[[x - lo], [hi - x]],
        fmt=marker,
        ms=3.6,
        capsize=1.7,
        color=color,
        elinewidth=0.9,
        capthick=0.8,
        label=name if legend else None,
    )


def plot(folder):
    scores = {
        (r["workload"], r["mode"], r["metric"]): r
        for r in read(folder / "summary.csv")
        if r["service_pps"] == "all"
    }
    style()
    fig, (left, right) = plt.subplots(1, 2, figsize=(5.5, 2.65), sharey=True, sharex=True)
    fig.subplots_adjust(left=0.133, right=0.98, top=0.76, bottom=0.18, wspace=0.115)
    left.set_title("(a) Joint MAE gap", fontsize=9)
    right.set_title("(b) Change in gap from local to pooled", fontsize=9)
    left.set_yticks(range(len(TARGETS)), TARGETS.values())
    left.set_ylim(4.48, -0.48)
    left.set_xticks([-0.1, 0, 0.1, 0.2])
    left.set_xlim(-0.157, 0.215)
    for i, name in enumerate(TARGETS):
        settings = ("local", "shared") if name == "mawi" else MODES
        for j, mode in enumerate(settings):
            y = i + (j - (len(settings) - 1) / 2) * 0.265
            interval(left, scores[name, mode, "joint"], y, MODES[mode], legend=i == 0)
        for j, (metric, mark) in enumerate(WINDOWS.items()):
            interval(
                right,
                scores[name, "shared", metric],
                i + (j - 0.5) * 0.34,
                mark,
                change=True,
                legend=i == 0,
            )
    for ax in (left, right):
        ax.axvline(0, color="0.35", lw=0.7)
        ax.grid(axis="x", lw=0.5, color="0.90")
        ax.axhspan(2.5, 3.5, color="0.945", zorder=0)
        ax.legend(
            loc="lower center",
            bbox_to_anchor=(0.5, 1.115),
            ncol=3,
            handletextpad=0.15,
            handlelength=1.1,
            columnspacing=0.75,
            frameon=False,
        )
    fig.text(
        0.55,
        0.025,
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
        fig.savefig(args.directory / f"shared-settings.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
