"""Show the effects of changing the WATCH trigger and its selected parameters."""

import argparse
from pathlib import Path

import matplotlib.pyplot as plt

from analysis.plot_fast_watch import gaps
from analysis.plot_floor import read

PARAMETERS = {
    "gated": ("Original parameters", "o", "#11659B"),
    "fast": ("Fast WATCH parameters", "^", "#AD4800"),
}
TRIGGERS = {
    "gated": ("Fast WATCH off", "o", "#11659B"),
    "fast": ("Fast WATCH on", "^", "#AD4800"),
}
PERFORMANCE = {
    "mae50": "50 ms MAE change\n(packets)",
    "cost": "Overhead change\n(percentage points)",
}


def figures(root):
    triggers = [
        dict(r, family=r["fixed_parameters"]) for r in read(root / "trigger.csv")
    ]
    selections = [
        dict(r, family=r["fixed_trigger"]) for r in read(root / "parameters.csv")
    ]
    title = "Fast WATCH on minus off"
    yield "trigger", gaps(triggers, PERFORMANCE, PARAMETERS, title)
    yield (
        "parameters",
        gaps(
            selections,
            PERFORMANCE,
            TRIGGERS,
            "Fast WATCH parameters minus original parameters",
        ),
    )
    yield (
        "timing",
        gaps(
            triggers,
            {
                "early_under": "Early underestimation\nchange (packets)",
                "mae10": "10 ms MAE change\n(packets)",
            },
            PARAMETERS,
            title,
        ),
    )
    yield (
        "bytes",
        gaps(
            triggers,
            {
                "crossing_bytes": "Added bytes per run\n(crossing episodes)",
                "miss_bytes": "Added bytes per run\n(other episodes)",
            },
            PARAMETERS,
            title,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    for name, fig in figures(root):
        for ext in ("pdf", "png"):
            fig.savefig(root / f"{name}.{ext}", dpi=400)
        plt.close(fig)
