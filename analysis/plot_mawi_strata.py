"""Show paired daily policy gaps by MAWI segment dilation and depth range."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_floor import read
from analysis.plot_horizons import style

SERIES = {
    "base": ("Daily scale only", "s", "#AD4800"),
    "stretched": ("Additional dilation", "o", "#11659B"),
}


def selected(path):
    return [
        r
        for r in read(path)
        if r["study"] == "matched"
        and r["analysis"] == "paired"
        and r["service_pps"] == "all"
        and r["window_ms"] == "joint"
    ]


def paired_plot(directory):
    daily = {
        (r["metric"], r["date"], r["stratum"]): r for r in selected(directory / "daily.csv")
    }
    means = {(r["metric"], r["stratum"]): r for r in selected(directory / "summary.csv")}
    dates = sorted({date for _, date, _ in daily})
    labels = []
    for date in dates:
        row = daily["upper", date, "base"]
        labels.append(f"Jun {int(date[-2:])}  ({row['base_events']}/{row['stretched_events']})")
    n = len(dates)
    fig, axes = plt.subplots(1, 2, figsize=(5.5, 2.86), sharex=True, sharey=True)
    fig.subplots_adjust(left=0.205, right=0.982, top=0.79, bottom=0.18, wspace=0.10)
    axes[0].set_yticks(range(n + 1), [*labels, "Mean"])
    axes[0].set_ylim(n + 0.6, -0.5)
    for ax, metric, title in zip(
        axes, ("lower", "upper"), ("(a) Thresholds 1–63", "(b) Thresholds 64–95"), strict=True
    ):
        ax.set_title(title, fontsize=9, pad=5)
        ax.axhspan(n - 0.5, n + 0.6, color="0.94")
        ax.axvline(0, color="0.4", lw=0.7)
        ax.set_xticks([-0.3, -0.2, -0.1, 0, 0.1], ["−0.3", "−0.2", "−0.1", "0", "0.1"])
        for j, date in enumerate(dates):
            x = [float(daily[metric, date, k]["difference"]) for k in SERIES]
            ax.plot(x, [j, j], lw=0.8, color="0.56")
        for i, (key, (label, marker, color)) in enumerate(SERIES.items()):
            points = [float(daily[metric, date, key]["difference"]) for date in dates]
            options = {
                "marker": marker,
                "color": color,
                "markerfacecolor": color if i else "white",
                "markersize": 4,
                "linestyle": "none",
            }
            ax.plot(points, range(n), label=label, **options)
            mean = means[metric, key]
            x, lo, hi = (float(mean[k]) for k in ("difference", "lo95", "hi95"))
            ax.errorbar(
                x,
                n + (i - 0.5) * 0.48,
                xerr=[[x - lo], [hi - x]],
                capsize=2,
                elinewidth=0.9,
                **options,
            )
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="upper center",
        ncol=2,
        frameon=False,
        handletextpad=0.16,
    )
    fig.supxlabel(
        "Contribution to joint MAE, depth minus PTT-INT (packets)", fontsize=9, y=0.008
    )
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="MAWI stratified analysis output")
    args = parser.parse_args()
    style()
    fig = paired_plot(args.directory)
    for ext in ("pdf", "png"):
        fig.savefig(args.directory / f"mawi-strata.{ext}", dpi=400)
    plt.close(fig)


if __name__ == "__main__":
    main()
