"""Plot performance and changes relative to a 72-packet hold."""

import argparse
from pathlib import Path
from statistics import fmean, stdev

import matplotlib.pyplot as plt

from analysis.plot_floor import COLUMNS, STYLES, panels, read
from experiments.generalization import PATTERNS, REFERENCE
from experiments.transfer import RATES


def performance(root):
    fig, axes = panels(
        [title for _, title in COLUMNS],
        ["Steady rise", "48", "72", "84"],
        "Traffic pattern or hold depth (packets)",
        STYLES,
    )
    rows = read(root / "seeds.csv")
    for col, (plan, _) in enumerate(COLUMNS):
        for i, kind in enumerate(PATTERNS):
            for j, (family, (_, marker, color)) in enumerate(STYLES.items()):
                selected = [
                    r
                    for r in rows
                    if r["service_pps"] == "all"
                    and r["plan"] == plan
                    and r["family"] == family
                    and r["kind"] == kind
                ]
                for ax, field in zip(axes[:, col], ("mae50", "cost"), strict=True):
                    values = [float(r[field]) for r in selected]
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
    return fig


def robustness(root):
    fig, axes = panels(
        [title for _, title in COLUMNS],
        [f"{rate:,}" for rate in RATES],
        "Service rate (packets/s)",
        STYLES,
    )
    rows = read(root / "summary.csv")
    for col, (plan, _) in enumerate(COLUMNS):
        for row in rows:
            if row["service_pps"] == "all" or row["plan"] != plan:
                continue
            family = row["family"]
            _, marker, color = STYLES[family]
            x = RATES.index(int(row["service_pps"])) + (list(STYLES).index(family) - 1.5) * 0.18
            for ax, field in zip(axes[:, col], ("mae50", "worst"), strict=True):
                ax.plot(x, float(row[field]), marker, color=color, ms=4)
    for ax, label in zip(axes[:, 0], ("Mean MAE", "Worst MAE"), strict=True):
        ax.set_ylim(bottom=0)
        ax.set_ylabel(f"{label} (packets)")
    return fig


def shifts(root):
    rates = {str(r): f"{r:,} packets/s" for r in RATES} | {"all": "All rates"}
    fig, axes = panels(
        [],
        ["Steady rise", "48", "84"],
        "Traffic pattern or hold depth (packets)",
        STYLES,
    )
    fig.subplots_adjust(hspace=0.37)
    for i, (ax, title) in enumerate(zip(axes.flat, rates.values(), strict=True)):
        ax.set_title(f"({chr(97 + i)}) {title}", fontsize=9, pad=3)
    kinds = [kind for kind in PATTERNS if kind != REFERENCE]
    for row in read(root / "shifts.csv"):
        if row["plan"] != "cap-1.0":
            continue
        ax = axes.flat[list(rates).index(row["service_pps"])]
        family = row["family"]
        _, marker, color = STYLES[family]
        x = kinds.index(row["kind"]) + (list(STYLES).index(family) - 1.5) * 0.18
        ax.vlines(x, float(row["lo95"]), float(row["hi95"]), color=color, lw=1)
        ax.plot(x, float(row["difference"]), marker, color=color, ms=4)
    for ax in axes.flat:
        ax.axhline(0, color="0.4", lw=0.8, zorder=1.6)
    low, high = zip(*(ax.get_ylim() for ax in axes.flat))
    for ax in axes[:, 0]:
        ax.set_ylim(min(low), max(high))
    fig.supylabel("MAE change from a 72-packet hold (packets)", fontsize=9, y=0.46)
    return fig


def figures(root):
    yield "patterns", performance(root)
    yield "robustness", robustness(root)
    yield "shifts", shifts(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
