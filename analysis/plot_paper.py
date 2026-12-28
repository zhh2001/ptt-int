"""Rebuild the numbered experimental figures from the published measurements."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

# Figure 2 is the architecture diagram. Several plotters produce files named
# windows or deployment, so each figure is identified by its input directory.
FIGURES = {
    1: "deployment/immediate-deployment",
    3: "variation/timing",
    4: "baselines/gaps",
    5: "joint/joint",
    6: "queue-queries/query-contributions",
    7: "lint/precision",
    8: "discreteness/discreteness",
    9: "refinement/refinement",
    10: "refined-online/refined-deployment",
    11: "online/deployment",
    12: "tuning-sensitivity/tuning-sensitivity",
    13: "queue-queries/queue-queries",
    14: "mawi/mawi",
    15: "mawi-strata/mawi-strata",
    16: "mawi-speed/mawi-speed",
    17: "mawi-immediate/mawi-immediate",
    18: "shared-settings/shared-settings",
    19: "immediate-sensitivity/immediate-sensitivity",
    20: "variation/windows",
    21: "applicability/placement",
}

# Each plotter writes beside its inputs. Work on copies in a temporary tree.
PLOTS = (
    ("immediate_online", "deployment"),
    ("timing", "baselines", "variation"),
    ("baselines", "baselines"),
    ("joint", "joint"),
    ("queue_queries", "queue-queries"),
    ("lint", "lint"),
    ("discreteness", "discreteness"),
    ("refinement", "refinement"),
    ("refined", "refined-online"),
    ("online", "online"),
    ("tuning_sensitivity", "tuning-sensitivity"),
    ("queue_queries", "mawi", "--mawi"),
    ("mawi_strata", "mawi-strata"),
    ("mawi_speed", "mawi-speed"),
    ("mawi_immediate", "mawi-immediate"),
    ("shared_settings", "shared-settings"),
    ("immediate_sensitivity", "immediate-sensitivity"),
    ("variation", "variation"),
    ("applicability", "applicability"),
)


def main():
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as folder:
        work = Path(folder)
        for csv in (ROOT / "data").rglob("*.csv"):
            dest = work / csv.relative_to(ROOT / "data")
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(csv, dest)
        for module, *args in PLOTS:
            paths = [arg if arg.startswith("--") else work / arg for arg in args]
            subprocess.run(
                [sys.executable, "-m", f"analysis.plot_{module}", *paths],
                cwd=ROOT,
                env={**os.environ, "MPLBACKEND": "Agg"},
                check=True,
            )
        output = Path(tempfile.mkdtemp(prefix="figures-", dir=build))
        for number, name in FIGURES.items():
            for ext in ("png", "pdf"):
                src = (work / name).with_suffix("." + ext)
                shutil.copyfile(src, output / f"fig-{number:02d}-{src.name}")
        print(output)


if __name__ == "__main__":
    main()
