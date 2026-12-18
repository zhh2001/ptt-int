"""Plot fan-in errors, overhead and the time distribution of reconstruction gains."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_calibration import paired, rates
from analysis.plot_floor import SEGMENTS, panels, read
from experiments.fanin import KINDS

COLUMNS = (("transfer", "Frozen transfer"), ("local", "Local calibration"))
LABELS = ("Together", "Staggered", "Waves")


def timing(root, *, columns=COLUMNS):
    fig, axes = panels(
        [title for _, title in columns], [*LABELS, "Mean"], "Flow start pattern", SEGMENTS
    )
    kinds = [*KINDS, "mean"]
    for row in read(root / "contributions.csv"):
        if (
            row["plan"] not in dict(columns)
            or row["service_pps"] != "all"
            or row["first"] not in ("ratelevel", "ratefloor")
        ):
            continue
        col = list(dict(columns)).index(row["plan"])
        ax = axes[int(row["first"] == "ratefloor"), col]
        segment = row["segment"]
        _, marker, color = SEGMENTS[segment]
        x = kinds.index(row["kind"]) + (list(SEGMENTS).index(segment) - 1) * 0.20
        ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=1)
        ax.plot(x, float(row["difference"]), marker, color=color, ms=4)
    for ax in axes.flat:
        ax.axhline(0, color="0.35", lw=0.8, zorder=1.6)
        ax.axvline(2.5, color="0.75", lw=0.6, ls="--")
    axes[0, 0].set_ylabel("No floor\nMAE gain (packets)")
    axes[1, 0].set_ylabel("With floor\nMAE gain (packets)")
    return fig


def figures(root):
    yield (
        "paired",
        paired(root, columns=COLUMNS, patterns=KINDS, labels=LABELS, xlabel="Flow start pattern"),
    )
    targets = {int(r["service_pps"]): float(r["target_pct"]) for r in read(root / "frozen.csv")}
    yield "rates", rates(root, columns=COLUMNS, targets={"local": targets})
    yield "timing", timing(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
