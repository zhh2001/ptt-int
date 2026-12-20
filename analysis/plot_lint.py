"""Plot LINT queue reconstruction and measured byte costs on T1."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.ticker import NullLocator

from analysis.baselines import BUDGETS
from analysis.plot_baselines import METHODS, PANELS, panels
from analysis.plot_floor import read
from analysis.plot_horizons import style

SERIES = {
    "gated": METHODS["gated"],
    "ratelevel": METHODS["ratelevel"],
    "ewma": ("LINT + floor, EWMA", "s", "#ad4800", "-."),
    "hold": ("LINT + floor, last value", "D", "#764894", ":"),
}


def tradeoff(rows, mode):
    fig, axes = panels(
        SERIES, "Test link overhead (%)", "50 ms MAE (packets, log scale)"
    )
    data = {
        (r["workload"], r["plan"], r["decoder"]): r
        for r in rows
        if r["family"] == "floor" and r["service_pps"] == "all"
    }
    for ax, w in zip(axes, PANELS, strict=True):
        for method, (_, marker, color, ls) in SERIES.items():
            base = method in ("gated", "ratelevel")
            prefix = method + "_" if base else ""
            decoder = "ewma" if base else method
            samples = [data[w, f"{mode}-{b:.2f}", decoder] for b in BUDGETS]
            ax.plot(
                [float(r[prefix + "cost"]) for r in samples],
                [float(r[prefix + "mae50"]) for r in samples],
                color=color,
                marker=marker,
                ls=ls,
                ms=3.7,
                lw=1.1,
                mfc="white" if base else color,
            )
        ax.set_yscale("log")
        ticks = [0.2, 0.5, 1, 2, 4]
        ax.set_yticks(ticks, [str(v) for v in ticks])
        ax.yaxis.set_minor_locator(NullLocator())
        ax.set_xticks([0.9, 1, 1.1] if mode == "mixture" else [0.8, 0.9, 1, 1.1])
    return fig


def decoders(rows):
    series = {
        "ewma": ("EWMA", "s", "#ad4800", "-"),
        "frozen": ("Last value, same reports", "o", "#11659B", "--"),
        "hold": ("Last value, retuned", "D", "#764894", ":"),
    }
    fig, axes = panels(series, "Window before crossing (ms)", "MAE (packets)")
    for ax, w in zip(axes, PANELS, strict=True):
        for decoder, (_, marker, color, ls) in series.items():
            row = next(
                r
                for r in rows
                if r["family"] == "floor"
                and r["plan"] == "mixture-1.00"
                and r["service_pps"] == "all"
                and r["workload"] == w
                and r["decoder"] == decoder
            )
            ax.plot(
                [10, 25, 50],
                [float(row[f"mae{x}"]) for x in (10, 25, 50)],
                color=color,
                marker=marker,
                ls=ls,
                ms=5 if decoder == "frozen" else 3.4,
                mfc="white" if decoder == "frozen" else color,
                lw=1.1,
            )
        ax.set_xticks([10, 25, 50])
    ax.set_ylim(bottom=0)
    return fig


def precision(rows):
    style()
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.55))
    fig.subplots_adjust(left=0.10, right=0.98, top=0.75, bottom=0.23, wspace=0.35)
    labels = ["1/64", "1/32", "1/16", "1/8", "1/4", "1/2"]
    for ax, field, title in zip(
        axes,
        ("cost", "mae50"),
        ("(a) Test link overhead (%)", "(b) 50 ms MAE (packets)"),
        strict=True,
    ):
        for family, name, fmt, color in (
            ("published", "Floating point", "o-", "#11659B"),
            ("q8", "Q8", "s--", "#ad4800"),
            ("integer", "Integer", "^:", "#08765A"),
        ):
            selected = {
                r["plan"]: r
                for r in rows
                if r["workload"] == "all"
                and r["family"] == family
                and r["decoder"] == "ewma"
            }
            ax.plot(
                labels,
                [float(selected["delta-" + x][field]) for x in labels],
                fmt,
                color=color,
                mfc="none" if family == "published" else color,
                ms={"published": 6, "integer": 4, "q8": 3}[family],
                lw=1,
                label=name,
            )
        ax.set_title(title, fontsize=9)
        ax.tick_params(axis="x", labelsize=8)
        ax.grid(axis="y", color="0.9", lw=0.55)
        ax.set_axisbelow(True)
    axes[0].set_ylim(bottom=0)
    axes[1].set_yscale("log")
    axes[1].yaxis.set_minor_locator(NullLocator())
    ticks = [0.5, 1, 2, 5, 10, 25]
    axes[1].set_yticks(ticks, [str(v) for v in ticks])
    fig.legend(
        *axes[0].get_legend_handles_labels(), loc="upper center", ncol=3, frameon=False
    )
    fig.supxlabel("Relative deviation threshold", fontsize=9, x=0.54)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    rows = read(root / "summary.csv")
    figures = {
        "mixture": tradeoff(rows, "mixture"),
        "single": tradeoff(rows, "single"),
        "decoders": decoders(rows),
        "precision": precision(rows),
    }
    for name, fig in figures.items():
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)


if __name__ == "__main__":
    main()
