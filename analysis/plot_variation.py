"""Plot paired window gaps, effects of queue reversals and error magnitudes."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from analysis.diagnosis import SEGMENTS
from analysis.plot_applicability import BLUE, DARK, ORANGE, TIMES, layout
from analysis.plot_baselines import PANELS
from analysis.plot_floor import read
from analysis.plot_horizons import style
from experiments.transfer import RATES


def windows(intervals):
    variants = (("50ms", "50 ms", "o", BLUE), ("50deq", "50 dequeues", "s", ORANGE))
    handles = [
        Line2D([], [], color=c, marker=m, ms=4, ls="none", label=label)
        for _, label, m, c in variants
    ]
    fig, axes = layout(
        PANELS.values(),
        "Service rate (packets/s)",
        "Depth MAE − predictive MAE (packets)",
        handles,
    )
    for ax, workload in zip(axes, PANELS, strict=True):
        ax.axhline(0, color="0.35", lw=0.7)
        for i, rate in enumerate(RATES):
            for dx, (segment, _, marker, color) in zip(
                (-0.10, 0.10), variants, strict=True
            ):
                row = intervals[workload, str(rate), segment]
                ax.vlines(
                    i + dx, float(row["lo95"]), float(row["hi95"]), color=color, lw=1.3
                )
                ax.plot(i + dx, float(row["difference"]), marker, ms=4, color=color)
        ax.set_xticks(range(3), [f"{r:,}" for r in RATES])
        ax.set_xlim(-0.5, 2.5)
    return fig


def decomposition(rows, intervals):
    handles = [
        Patch(color=BLUE, label="Variation"),
        Patch(facecolor="white", edgecolor=ORANGE, hatch="////", label="Cancellation"),
        Line2D([], [], marker="D", color=DARK, ls="none", ms=4, label="Net gap"),
    ]
    titles = [f"{r:,} packets/s" for r in RATES] + ["Equal rate weights"]
    fig, axes = layout(
        titles, "Time before crossing (ms)", "MAE gap contribution (packets)", handles
    )
    for ax, rate in zip(axes, (*map(str, RATES), "all"), strict=True):
        ax.axhline(0, color="0.35", lw=0.7)
        for i, segment in enumerate(SEGMENTS):
            key = "batches", rate, segment
            r = rows[key]
            ax.bar(i - 0.16, float(r["variation_gap"]), 0.29, color=BLUE)
            ax.bar(
                i + 0.16,
                float(r["cancellation_gain"]),
                0.29,
                edgecolor=ORANGE,
                facecolor="white",
                hatch="////",
                lw=0.75,
            )
            ci = intervals[key]
            ax.vlines(i, float(ci["lo95"]), float(ci["hi95"]), color=DARK, lw=1.2)
            ax.plot(i, float(r["gap"]), "D", ms=3.5, color=DARK)
        ax.set_xticks(range(3), TIMES)
    return fig


def tails(rows, bounds):
    ci = {
        (r["workload"], r["service_pps"], int(r["threshold"])): r
        for r in bounds
        if r["mode"] == "mixture" and r["segment"] == "50ms"
    }
    style()
    fig, axes = plt.subplots(2, 2, sharex=True, sharey="row", figsize=(5.5, 4.4))
    fig.subplots_adjust(
        left=0.17, right=0.98, top=0.86, bottom=0.13, wspace=0.12, hspace=0.32
    )
    panels = (
        ("all", "all", "Equal workload weights"),
        ("batches", "2000", "Random batches at 2,000 packets/s"),
    )
    for col, (workload, rate, title) in enumerate(panels):
        top, bottom = axes[:, col]
        data = [
            r
            for r in rows
            if r["mode"] == "mixture"
            and r["segment"] == "50ms"
            and r["workload"] == workload
            and r["service_pps"] == rate
            and r["kind"] == "all"
        ]
        x = [int(r["threshold"]) for r in data]
        top.set_title(f"({'ab'[col]}) {title}", fontsize=9)
        bottom.set_title(f"({'cd'[col]}) {title}", fontsize=9)
        for family, name, fmt, color in (
            ("gated", "Predictive", "o-", BLUE),
            ("ratelevel", "Rate-aware depth", "s--", ORANGE),
        ):
            top.plot(
                x,
                [float(r[family]) * 100 for r in data],
                fmt,
                color=color,
                label=name,
                ms=4,
                mfc="white",
                lw=1.2,
            )
        bottom.bar(
            x,
            [float(r["exact_contribution"]) for r in data],
            color="#aac6d2",
            width=0.65,
        )
        for k in x:
            interval = ci[workload, rate, k]
            bottom.vlines(
                k, float(interval["lo95"]), float(interval["hi95"]), color=DARK, lw=1.25
            )
            bottom.plot(k, float(interval["difference"]), "D", color=DARK, ms=3)
        bottom.axhline(0, color="0.4", lw=0.6)
        bottom.set_xticks(x)
    for ax in axes.flat:
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="0.90", lw=0.6)
    axes[0, 0].set_ylabel("P(|error| ≥ k) (%)")
    axes[1, 0].set_ylabel("MAE gap from\n|error| = k (packets)")
    if all(min(line.get_ydata()) > 0 for ax in axes[0] for line in ax.lines):
        axes[0, 0].set_yscale("log")
        axes[0, 0].set_yticks([0.3, 1, 3, 10, 30], ["0.3", "1", "3", "10", "30"])
        axes[0, 0].minorticks_off()
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="upper center",
        ncol=2,
        frameon=False,
    )
    fig.supxlabel("Absolute queue depth error k (packets)", fontsize=9, x=0.56)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root

    def index(name):
        return {
            (r["workload"], r["service_pps"], r["segment"]): r
            for r in read(root / name)
            if r["mode"] == "mixture" and r.get("kind", "all") == "all"
        }

    intervals = index("intervals.csv")
    for name, fig in (
        ("windows", windows(intervals)),
        ("variation", decomposition(index("segment_means.csv"), intervals)),
        ("tails", tails(read(root / "tails.csv"), read(root / "tail_intervals.csv"))),
    ):
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)


if __name__ == "__main__":
    main()
