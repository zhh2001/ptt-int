"""Visualize queue error accounting and out-of-sample gap estimates."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from analysis.diagnosis import SEGMENTS, STATES
from analysis.plot_baselines import PANELS
from analysis.plot_floor import read
from analysis.plot_horizons import style

BLUE, ORANGE, DARK = "#11659B", "#B55009", "#253a40"
TIMES = ("50–25", "25–10", "10–0")


def layout(titles, xlabel, ylabel, handles):
    style()
    fig, axes = plt.subplots(2, 2, figsize=(5.5, 4.25), sharex=True, sharey=True)
    fig.subplots_adjust(
        left=0.16, right=0.98, top=0.855, bottom=0.14, wspace=0.10, hspace=0.32
    )
    for i, (ax, title) in enumerate(zip(axes.flat, titles, strict=True)):
        ax.set_title(f"({chr(97 + i)}) {title}", fontsize=9)
        ax.grid(axis="y", color="0.90", lw=0.6)
        ax.set_axisbelow(True)
    fig.legend(
        handles=handles,
        loc="upper center",
        ncol=len(handles),
        frameon=False,
        handletextpad=0.45,
        columnspacing=1.2,
        handlelength=1.5,
    )
    fig.supxlabel(xlabel, x=0.56, fontsize=9)
    if ylabel:
        fig.supylabel(ylabel, fontsize=9)
    return fig, axes.flat


def decomposition(rows, intervals):
    handles = [
        Patch(color=BLUE, label="Prior reports"),
        Patch(color=ORANGE, label="Current reports"),
        Line2D([], [], marker="D", color=DARK, ls="none", ms=4, label="Net gap"),
    ]
    fig, axes = layout(
        PANELS.values(),
        "Time before crossing (ms)",
        "MAE gap contribution (packets)",
        handles,
    )
    for ax, w in zip(axes, PANELS, strict=True):
        for i, s in enumerate(SEGMENTS):
            row = rows[w, s]
            ci = intervals[w, s]
            ax.bar(i - 0.15, float(row["carry_gap"]), 0.26, color=BLUE)
            ax.bar(i + 0.15, float(row["correction_gain"]), 0.26, color=ORANGE)
            ax.vlines(
                i, float(ci["lo95"]), float(ci["hi95"]), color=DARK, lw=1.15, zorder=3
            )
            ax.plot(i, float(row["gap"]), "D", color=DARK, ms=3.5, zorder=4)
        ax.axhline(0, color="0.35", lw=0.7)
        ax.set_yticks([-0.08, -0.04, 0, 0.04])
        ax.set_xticks(range(3), TIMES)
    return fig


def placement(rows):
    colors = ("#bdd8e7", "#338297", ORANGE)
    handles = [
        Patch(color=c, label=s.upper()) for c, s in zip(colors, STATES, strict=True)
    ]
    fig, axes = layout(
        PANELS.values(), "Time before crossing (ms)", "Reports per event", handles
    )
    for ax, w in zip(axes, PANELS, strict=True):
        for i, s in enumerate(SEGMENTS):
            for offset, family in ((-0.17, "gated"), (0.17, "ratelevel")):
                bottom = 0
                for state, color in zip(STATES, colors, strict=True):
                    n = float(rows[w, s][f"{family}_{state}_samples"])
                    ax.bar(i + offset, n, 0.30, bottom=bottom, color=color)
                    bottom += n
        ax.set_xticks(range(3), ["P  D\n" + t for t in TIMES])
    fig.subplots_adjust(bottom=0.18)
    return fig


def validation(root):
    models = (
        ("rate_only", "Rate and segment", "s", ORANGE),
        ("queue", "With queue features", "o", BLUE),
    )
    handles = [
        Line2D([], [], marker=m, color=c, ms=4, ls="none", label=label)
        for _, label, m, c in models
    ]
    rows = {
        (r["mode"], r["split"], r["workload"], r["model"]): float(r["mae"])
        for r in read(root / "validation.csv")
    }
    panels = [
        ("mixture", "seed", "Mixture, seed held out"),
        ("single", "seed", "Single, seed held out"),
        ("mixture", "workload", "Mixture, workload held out"),
        ("single", "workload", "Single, workload held out"),
    ]
    fig, axes = layout(
        [title for _, _, title in panels],
        "Event-level gap prediction MAE (packets)",
        None,
        handles,
    )
    fig.subplots_adjust(left=0.185)
    for ax, (mode, split, _) in zip(axes, panels, strict=True):
        for i, w in enumerate(PANELS):
            x = [rows[mode, split, w, m] for m, *_ in models]
            y = [3 - i + 0.12, 3 - i - 0.12]
            ax.plot(x, y, color="0.4", lw=1.1)
            for val, height, (_, _, marker, c) in zip(x, y, models, strict=True):
                ax.plot(
                    val,
                    height,
                    marker,
                    color=c,
                    ms=4,
                    markerfacecolor="white" if marker == "s" else c,
                )
        ax.set_yticks(range(4), ["All", "Batches", "Fan-in", "Controlled"])
        ax.set_ylim(-0.55, 3.55)
        ax.axhline(0.5, color="0.7", lw=0.6, ls="--")
    return fig


def figures(root):
    rows = {
        (r["workload"], r["segment"]): r
        for r in read(root / "summary.csv")
        if r["mode"] == "mixture" and r["service_pps"] == "all"
    }
    intervals = {
        (r["workload"], r["segment"]): r
        for r in read(root / "intervals.csv")
        if r["mode"] == "mixture"
    }
    yield "decomposition", decomposition(rows, intervals)
    yield "placement", placement(rows)
    yield "validation", validation(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)
