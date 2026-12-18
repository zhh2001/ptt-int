"""Show held-out errors and overhead after whole-run cost matching."""

import argparse
from pathlib import Path
from statistics import fmean, stdev

import matplotlib.pyplot as plt

from analysis.plot_floor import STYLES, panels, read
from analysis.plot_horizons import style
from analysis.plot_rate_control import legend
from experiments.generalization import PATTERNS
from experiments.transfer import RATES

COLUMNS = (("cap-1.0", "Original 1% cap"), ("matched", "Calibrated to 1%"))
TRIGGERS = {"ratelevel": ("No floor", "o", "#11659B"), "ratefloor": ("With floor", "s", "#AD4800")}


def paired(
    root,
    *,
    columns=COLUMNS,
    patterns=PATTERNS,
    labels=("Rise", "48", "72", "84"),
    xlabel="Traffic pattern or hold depth (packets)",
):
    kinds = [*patterns, "mean"]
    fig, axes = panels(
        [title for _, title in columns],
        [*labels, "Mean"],
        xlabel,
        TRIGGERS,
    )
    for i, filename in enumerate(("differences", "cost_gaps")):
        for r in read(root / f"{filename}.csv"):
            if (
                r["service_pps"] != "all"
                or r["plan"] not in dict(columns)
                or r["kind"] not in kinds
                or r["first"] not in TRIGGERS
            ):
                continue
            ax = axes[i, list(dict(columns)).index(r["plan"])]
            _, marker, color = TRIGGERS[r["first"]]
            x = kinds.index(r["kind"]) + (list(TRIGGERS).index(r["first"]) - 0.5) * 0.27
            ax.vlines(x, float(r["lo95"]), float(r["hi95"]), color=color, lw=1.1)
            ax.plot(x, float(r["difference"]), marker, color=color, ms=4)
    for ax in axes.flat:
        ax.axhline(0, color="0.35", lw=0.8, zorder=1.6)
        ax.axvline(len(patterns) - 0.5, color="0.75", lw=0.6, ls="--")
    axes[0, 0].set_ylabel("MAE gap (packets)")
    axes[1, 0].set_ylabel("Overhead gap\n(percentage points)")
    fig.suptitle("Rate-aware depth minus predictive", y=0.913, fontsize=9)
    fig.subplots_adjust(top=0.76)
    return fig


def rates(root, *, columns=COLUMNS, targets=None):
    rates = [str(rate) for rate in RATES] + ["all"]
    fig, axes = panels(
        [title for _, title in columns],
        [f"{rate:,}" for rate in RATES] + ["All"],
        "Service rate (packets/s)",
        STYLES,
    )
    rows = read(root / "seeds.csv")
    for col, (plan, _) in enumerate(columns):
        for i, rate in enumerate(rates):
            for j, (family, (_, marker, color)) in enumerate(STYLES.items()):
                selected = [
                    r
                    for r in rows
                    if r["service_pps"] == rate and r["plan"] == plan and r["family"] == family
                ]
                for ax, field in zip(axes[:, col], ("mae50", "cost"), strict=True):
                    seeds = {int(r["seed"]) for r in selected}
                    values = [
                        fmean(float(r[field]) for r in selected if int(r["seed"]) == seed)
                        for seed in sorted(seeds)
                    ]
                    ax.errorbar(
                        i + (j - 1.5) * 0.18,
                        fmean(values),
                        yerr=stdev(values),
                        fmt=marker,
                        ms=4,
                        capsize=1.6,
                        elinewidth=0.8,
                        color=color,
                    )
    axes[0, 0].set_ylabel("MAE (packets)")
    axes[0, 0].set_ylim(bottom=0)
    axes[1, 0].set_ylabel("Link overhead (%)")
    for (plan, _), ax in zip(columns, axes[1], strict=True):
        if targets and plan in targets:
            values = [targets[plan][r] for r in RATES]
            for i, target in enumerate([*values, fmean(values)]):
                ax.hlines(target, i - 0.42, i + 0.42, color="0.35", lw=0.8, ls="--", zorder=1.6)
        else:
            ax.axhline(1, color="0.35", lw=0.8, ls="--", zorder=1.6)
    return fig


def sensitivity(root):
    style()
    fig, axes = plt.subplots(1, 2, sharey=True, figsize=(5.5, 2.65))
    fig.subplots_adjust(left=0.11, right=0.98, bottom=0.21, top=0.67, wspace=0.12)
    legend(fig, STYLES.values())
    plans = ["low", "matched", "high"]
    for row in read(root / "summary.csv"):
        if row["service_pps"] != "all" or row["plan"] not in plans:
            continue
        _, marker, color = STYLES[row["family"]]
        x = plans.index(row["plan"]) + (list(STYLES).index(row["family"]) - 1.5) * 0.18
        for ax, field in zip(axes, ("mae50", "worst"), strict=True):
            ax.plot(x, float(row[field]), marker, color=color, ms=4)
    for ax, title in zip(axes, ("(a) Mean across patterns", "(b) Worst pattern"), strict=True):
        ax.set_title(title, fontsize=9)
        ax.set_xticks(range(3), ["Lower", "1%", "Upper"])
        ax.set_xlim(-0.5, 2.5)
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    axes[0].set_ylim(bottom=0)
    axes[0].set_ylabel("MAE (packets)")
    fig.supxlabel("Calibration target within the common range", fontsize=9, x=0.54)
    return fig


def figures(root):
    yield "paired", paired(root)
    yield "rates", rates(root)
    yield "sensitivity", sensitivity(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
