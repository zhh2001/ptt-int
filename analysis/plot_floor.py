"""Plot the high-depth sampling floor, time contributions and transfer results."""

import argparse
import csv
from pathlib import Path
from statistics import fmean, stdev

import matplotlib as mpl
import matplotlib.pyplot as plt

from analysis.plot_horizons import style
from analysis.plot_rate_control import legend
from experiments.transfer import RATES

STYLES = {
    "gated": ("Predictive", "o", "#11659B"),
    "floor": ("Predictive with floor", "s", "#AD4800"),
    "ratelevel": ("Rate-aware depth", "^", "#08765A"),
    "ratefloor": ("Depth with floor", "D", "#764894"),
}
COLUMNS = (("cap-1.0", "1% tuning cap"), ("common", "Common tuning cost"))
SEGMENTS = {
    "first25": ("50 to 25 ms", "o", "#11659B"),
    "next15": ("25 to 10 ms", "s", "#AD4800"),
    "last10": ("Last 10 ms", "^", "#08765A"),
}


def read(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def panels(titles, labels, xlabel, styles):
    style()
    fig, axes = plt.subplots(2, 2, sharex=True, sharey="row", figsize=(5.5, 4.0))
    fig.subplots_adjust(
        left=0.135,
        right=0.98,
        bottom=0.15,
        top=0.78 if len(styles) == 4 else 0.84,
        wspace=0.12,
        hspace=0.16,
    )
    legend(fig, styles.values())
    for i, title in enumerate(titles):
        axes[0, i].set_title(f"({chr(97 + i)}) {title}", fontsize=9)
    for ax in axes.flat:
        ax.set_xticks(range(len(labels)), labels)
        ax.set_xlim(-0.5, len(labels) - 0.5)
        ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    fig.supxlabel(xlabel, fontsize=9, x=0.55)
    return fig, axes


def performance(root, *, transfer=False):
    if transfer:
        columns = (("budgets", "Mixed, set 1"), ("controls", "Mixed, set 2"))
        labels = ("0.8", "0.9", "1.0")
        xlabel = "Tuning cap (%)"
    else:
        columns = COLUMNS
        labels = [f"{rate:,}" for rate in RATES]
        xlabel = "Service rate (packets/s)"
    fig, axes = panels([title for _, title in columns], labels, xlabel, STYLES)
    for col, (name, _) in enumerate(columns):
        folder = root / (name if transfer else "confirmation")
        rows = read(folder / "seeds.csv")
        for i, label in enumerate(labels):
            rate = "all" if transfer else str(RATES[i])
            plan = f"cap-{label}" if transfer else name
            for j, (family, (_, marker, color)) in enumerate(STYLES.items()):
                selected = [
                    r
                    for r in rows
                    if r["service_pps"] == rate and r["plan"] == plan and r["family"] == family
                ]
                for ax, k in zip(axes[:, col], ("mae50", "cost"), strict=True):
                    values = [float(r[k]) for r in selected]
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


def contributions(root):
    labels = [f"{rate:,}" for rate in RATES] + ["All"]
    fig, axes = panels(
        [title for _, title in COLUMNS], labels, "Service rate (packets/s)", SEGMENTS
    )
    rows = read(root / "confirmation" / "differences.csv")
    rates = [str(rate) for rate in RATES] + ["all"]
    for r in rows:
        key = r["metric"]
        if (
            key not in SEGMENTS
            or r["second"] != "floor"
            or r["first"] not in ("gated", "ratefloor")
        ):
            continue
        if r["plan"] not in dict(COLUMNS):
            continue
        col = list(dict(COLUMNS)).index(r["plan"])
        ax = axes[int(r["first"] == "ratefloor"), col]
        _, marker, color = SEGMENTS[key]
        x = rates.index(r["service_pps"]) + (list(SEGMENTS).index(key) - 1) * 0.21
        ax.vlines(x, float(r["lo95"]), float(r["hi95"]), color=color, lw=1)
        ax.plot(x, float(r["difference"]), marker, color=color, ms=4)
    for ax in axes.flat:
        ax.axhline(0, color="0.4", lw=0.8, zorder=1.6)
    axes[0, 0].set_ylabel("Gain over original\n(packets)")
    axes[1, 0].set_ylabel("Gain over depth\nwith floor (packets)")
    return fig


def figures(root):
    yield "rates", performance(root)
    yield "segments", contributions(root)
    yield "transfer", performance(root, transfer=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for suffix in ("pdf", "png"):
            fig.savefig(root / f"{name}.{suffix}", dpi=400)
        plt.close(fig)
