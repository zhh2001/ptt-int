"""Plot the fan-in test results and paired gains from retuning at the prior cost."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_calibration import paired, rates
from analysis.plot_fanin import LABELS, timing
from analysis.plot_floor import STYLES, read
from analysis.plot_horizons import style
from analysis.plot_rate_control import legend
from experiments.fanin import KINDS
from experiments.transfer import RATES

COLUMNS = (("matched", "Matched overhead"), ("single", "Single configuration"))


def gains(root):
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.85))
    fig.subplots_adjust(left=0.12, right=0.98, bottom=0.21, top=0.69, wspace=0.39)
    legend(fig, STYLES.values())
    labels = [str(r) for r in RATES] + ["all"]
    for row in read(root / "retuning.csv"):
        ax = axes[int(row["metric"] == "cost")]
        family = row["family"]
        _, marker, color = STYLES[family]
        x = labels.index(row["service_pps"]) + (list(STYLES).index(family) - 1.5) * 0.18
        ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=1)
        ax.plot(x, float(row["difference"]), marker, color=color, ms=4)
    for ax, title in zip(
        axes, ("(a) MAE reduction (packets)", "(b) Overhead reduction (pp)"), strict=True
    ):
        ax.set_title(title, fontsize=9)
        ax.set_xticks(range(4), [f"{r:,}" for r in RATES] + ["All"])
        ax.set_xlim(-0.5, 3.5)
        ax.axhline(0, color="0.35", lw=0.8)
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    fig.supxlabel("Service rate (packets/s)", fontsize=9, x=0.55)
    return fig


def figures(root):
    yield (
        "paired",
        paired(root, columns=COLUMNS, patterns=KINDS, labels=LABELS, xlabel="Flow start pattern"),
    )
    targets = {
        int(r["service_pps"]): float(r["target_pct"])
        for r in read(root / "plans.csv")
        if r["plan"] == "matched"
    }
    yield "rates", rates(root, columns=COLUMNS, targets={plan: targets for plan, _ in COLUMNS})
    yield "timing", timing(root, columns=COLUMNS)
    yield "retuning", gains(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
