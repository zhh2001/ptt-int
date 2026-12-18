"""Plot frozen budget curves and paired gaps on three T1 workloads."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import NullLocator

from analysis.baselines import BUDGETS
from analysis.plot_floor import read
from analysis.plot_horizons import style

PANELS = {
    "holds": "Controlled queues",
    "fanin": "UDP fan-in",
    "batches": "Random batches",
    "all": "Equal workload weights",
}
METHODS = {
    "gated": ("Predictive", "o", "#11659B", "-"),
    "ratelevel": ("Rate-aware depth", "^", "#08765A", "--"),
    "delta": ("Fixed change", "s", "#AD4800", "-."),
    "periodic": ("Periodic", "D", "#764894", ":"),
    "reactive": ("Event-triggered", "v", "#555555", "--"),
}
MODES = {
    "mixture": ("Whole-run mixture", "o", "#11659B", "none"),
    "single": ("Single configuration", "s", "#AD4800", "none"),
}


def panels(series, x, y):
    style()
    fig, axes = plt.subplots(2, 2, figsize=(5.5, 4.4), sharex=True, sharey=True)
    fig.subplots_adjust(
        left=0.14,
        right=0.975,
        top=0.81 if len(series) > 2 else 0.86,
        bottom=0.14,
        wspace=0.12,
        hspace=0.32,
    )
    for ax, (name, title) in zip(axes.flat, PANELS.items(), strict=True):
        letter = chr(97 + list(PANELS).index(name))
        ax.set_title(f"({letter}) {title}", fontsize=9)
        ax.grid(axis="y", color="0.90", lw=0.5)
        ax.set_axisbelow(True)
    handles = [
        Line2D([], [], label=label, marker=marker, color=color, ls=ls, ms=4, lw=1)
        for label, marker, color, ls in series.values()
    ]
    fig.legend(
        handles=handles,
        ncol=min(len(handles), 3),
        loc="upper center",
        frameon=False,
        columnspacing=1.2,
        handletextpad=0.45,
        handlelength=1.7,
    )
    fig.supxlabel(x, x=0.55, fontsize=9)
    fig.supylabel(y, fontsize=9)
    return fig, axes.flat


def tradeoff(root, mode):
    fig, axes = panels(
        METHODS, "Test link overhead (%)", "50 ms MAE (packets, log scale)"
    )
    for ax, workload in zip(axes, PANELS, strict=True):
        path = root if workload == "all" else root / workload
        rows = {
            (r["family"], r["plan"]): r
            for r in read(path / "summary.csv")
            if r.get("service_pps", "all") == "all"
        }
        for family, (_, marker, color, ls) in METHODS.items():
            points = [rows[family, f"{mode}-{b:.2f}"] for b in BUDGETS]
            ax.plot(
                [float(r["cost"]) for r in points],
                [float(r["mae50"]) for r in points],
                marker=marker,
                color=color,
                ls=ls,
                ms=3.5,
                lw=1.05,
                markerfacecolor="white" if family == "ratelevel" else color,
            )
        ax.set_yscale("log")
        ticks = [0.2, 0.5, 1, 2, 5, 10]
        ax.set_yticks(ticks, [str(v) for v in ticks])
        ax.yaxis.set_minor_locator(NullLocator())
        ax.set_xticks([0.9, 1.0, 1.1] if mode == "mixture" else [0.8, 0.9, 1.0, 1.1])
    return fig


def depth_gaps(root, workload):
    if workload == "all":
        data = {
            r["plan"]: r
            for r in read(root / "differences.csv")
            if r["family"] == "ratelevel" and r["metric"] == "mae50"
        }
    else:
        data = {
            r["plan"]: r
            for r in read(root / workload / "differences.csv")
            if r["service_pps"] == "all"
            and r["kind"] == "mean"
            and r["first"] == "ratelevel"
        }
    for row in read(root / "differences.csv"):
        if row["workload"] == workload and row["metric"] in ("mae10", "mae25"):
            data[row["plan"], row["metric"]] = row
    return data


def gaps(root, *, sensitivity=False):
    xlabel = "Pre-crossing window (ms)" if sensitivity else "Tuning budget (%)"
    labels = ["50", "25", "10"] if sensitivity else [f"{b:.2f}" for b in BUDGETS]
    fig, axes = panels(MODES, xlabel, "Depth minus predictive MAE (packets)")
    for ax, workload in zip(axes, PANELS, strict=True):
        data = depth_gaps(root, workload)
        for i, (mode, (_, marker, color, _)) in enumerate(MODES.items()):
            for j, label in enumerate(labels):
                if sensitivity:
                    key = f"{mode}-1.00"
                    r = data[key] if label == "50" else data[key, "mae" + label]
                else:
                    r = data[f"{mode}-{label}"]
                x = j + (i - 0.5) * 0.27
                ax.vlines(x, float(r["lo95"]), float(r["hi95"]), color=color, lw=1.15)
                ax.plot(x, float(r["difference"]), marker=marker, ms=3.5, color=color)
        ax.axhline(0, color="0.3", lw=0.65, zorder=1)
        ax.set_xticks(range(len(labels)), labels)
        ax.set_xlim(-0.5, len(labels) - 0.5)
    return fig


def figures(root):
    for mode in MODES:
        yield mode, tradeoff(root, mode)
    yield "gaps", gaps(root)
    yield "windows", gaps(root, sensitivity=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)
