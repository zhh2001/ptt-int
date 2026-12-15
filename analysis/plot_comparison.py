"""Plot the measured byte cost and pre-crossing errors of the frozen policies."""

import argparse
import csv
from pathlib import Path
from statistics import fmean

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.font_manager import findfont

STYLES = {
    "ptt": ("PTT-INT", "#0066AC", "o"),
    "fixed": ("Fixed", "#C24D00", "s"),
    "periodic": ("Periodic", "#765497", "^"),
    "delta": ("Change", "#00765E", "D"),
}


def read_primary(path, window):
    with path.open(newline="") as stream:
        return [r for r in csv.DictReader(stream) if int(r["window_ms"]) == window]


def plot(root, window, cap):
    findfont("Times New Roman", fallback_to_default=False)
    mpl.rcParams.update(
        {
            "font.family": "Times New Roman",
            "font.size": 9,
            "pdf.fonttype": 42,
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.linewidth": 0.6,
            "xtick.major.size": 3,
            "ytick.major.size": 3,
        }
    )
    rows = read_primary(root / "comparison.csv", window)
    heldout = read_primary(root / "heldout.csv", window)
    fig, (left, right) = plt.subplots(1, 2, figsize=(5.5, 2.65), sharey=True)
    fig.subplots_adjust(left=0.115, right=0.98, bottom=0.19, top=0.735, wspace=0.12)
    for i, (name, (title, color, marker)) in enumerate(STYLES.items()):
        selected = {
            r["policy"]: r for r in rows if r["budget_pct"] and r["policy"].startswith(name + "-")
        }
        left.errorbar(
            [float(r["overhead_pct"]) for r in selected.values()],
            [float(r["mae_packets"]) for r in selected.values()],
            yerr=[float(r["sd_packets"]) for r in selected.values()],
            fmt=marker,
            ms=4,
            color=color,
            capsize=1.6,
            elinewidth=0.8,
            label=title,
            mfc=color if name == "ptt" else "white",
            mew=0.9,
        )
        policy = next(
            (
                r["policy"]
                for r in rows
                if r["budget_pct"] and r["policy"] in selected and float(r["budget_pct"]) == cap
            ),
            None,
        )
        if not policy:
            raise ValueError(f"No {name} configuration at {cap}%")
        for group, field in enumerate(("slow", "fast")):
            values = [float(r[field]) for r in heldout if r["policy"] == policy and r[field]]
            x = group + (i - 1.5) * 0.19
            offsets = [(j - (len(values) - 1) / 2) * 0.13 / len(values) for j in range(len(values))]
            right.scatter(
                [x + dx for dx in offsets],
                values,
                color=color,
                alpha=0.75,
                s=9,
                marker=marker,
                lw=0,
            )
            right.plot([x - 0.068, x + 0.068], [fmean(values)] * 2, color="black", lw=1.2)
    left.set_title("(a) Frozen configurations", fontsize=9)
    right.set_title(f"(b) {cap:g}% tuning budget", fontsize=9)
    right.set_xticks([0, 1], ["Slow rise", "Fast rise"])
    right.set_xlim(-0.49, 1.49)
    left.set_xlabel("Link byte overhead (%)")
    left.set_ylabel(f"{window} ms MAE (packets)")
    left.set_xticks([0.6, 1, 1.4, 1.8])
    if min(left.dataLim.ymin, right.dataLim.ymin) > 0:
        left.set_yscale("log", base=2)
        left.yaxis.set_major_locator(mpl.ticker.LogLocator(base=2, numticks=12))
        left.yaxis.set_major_formatter(mpl.ticker.StrMethodFormatter("{x:g}"))
        left.yaxis.set_minor_locator(mpl.ticker.NullLocator())
    for ax in (left, right):
        ax.grid(axis="y", color="0.88", lw=0.45)
        ax.set_axisbelow(True)
    fig.legend(loc="upper center", ncol=4, frameon=False, handletextpad=0.2, columnspacing=1.4)
    for suffix in ("pdf", "png"):
        fig.savefig(root / f"comparison.{suffix}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--window-ms", type=int, default=50)
    parser.add_argument("--budget", type=float, default=1.0)
    args = parser.parse_args()
    plot(args.root, args.window_ms, args.budget)
