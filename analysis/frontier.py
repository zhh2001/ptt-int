"""Freeze whole-run policy probabilities at common expected tuning costs."""

import csv
from collections import defaultdict
from typing import NamedTuple

from analysis.compare import write_csv
from analysis.rate_control import selected_plans
from analysis.replay import Policy
from experiments.transfer import RATES

CAPS = (0.8, 0.9, 1.0)
FAMILIES = ("gated", "ratelevel")


class Point(NamedTuple):
    cost: float
    mae: float
    label: str


def frontier(points, *, secondary=None):
    """Return the decreasing lower hull, optionally breaking loss ties by a second loss."""

    def loss(p):
        return p.mae, secondary[p.label] if secondary is not None else 0

    def slope_terms(a, b, width):
        return tuple((y - x) * width for x, y in zip(loss(a), loss(b)))

    hull = []
    for p in sorted(points, key=lambda p: (p.cost, loss(p), p.label)):
        if hull and (p.cost == hull[-1].cost or loss(p) >= loss(hull[-1])):
            continue
        while len(hull) >= 2:
            a, b = hull[-2:]
            # Compare slopes without division. On a straight primary segment
            # the secondary slopes decide which intermediate vertices survive.
            if slope_terms(a, b, p.cost - b.cost) < slope_terms(b, p, b.cost - a.cost):
                break
            hull.pop()
        hull.append(p)
    return hull


def weights(hull, target):
    for i, p in enumerate(hull):
        if p.cost == target:
            return [(p, 1.0)]
        if p.cost > target:
            if i:
                a = hull[i - 1]
                upper = (target - a.cost) / (p.cost - a.cost)
                return [(a, 1 - upper), (p, upper)]
            break
    raise ValueError(f"target {target}% outside available cost range")


def freeze(budgets, controls, root):
    candidates = defaultdict(dict)
    shared = selected_plans(controls)["shared"]
    for folder, family in zip((budgets, controls), FAMILIES, strict=True):
        with (folder / "tuning.csv").open(newline="") as stream:
            for r in csv.DictReader(stream):
                label = r["policy"]
                if label.startswith(family + "-"):
                    candidates[int(r["service_pps"]), family][label] = Point(
                        float(r["overhead_pct"]), float(r["mae_packets"]), label
                    )
    vertices, plans = [], []
    for rate in RATES:
        for family in FAMILIES:
            options = candidates[rate, family]
            hull = frontier(options.values())
            for p in hull:
                vertices.append(dict(service_pps=rate, family=family, **p._asdict()))
            fixed = options[shared[1.0, family].label]
            choices = [("shared", 1.0, [(fixed, 1.0)])]
            choices.extend(("matched", cap, weights(hull, cap)) for cap in CAPS)
            for mode, cap, pair in choices:
                for p, probability in pair:
                    plans.append(
                        {
                            "service_pps": rate,
                            "family": family,
                            "mode": mode,
                            "budget_pct": cap,
                            "policy": p.label,
                            "probability": probability,
                            "tune_cost_pct": p.cost,
                            "tune_mae": p.mae,
                        }
                    )
    write_csv(root / "frontier.csv", vertices)
    write_csv(root / "plans.csv", plans)


class Cost(NamedTuple):
    cost: float
    policy: Policy


def calibrate(costs):
    """Interpolate neighboring original endpoints using only independent byte costs."""
    ranges = {
        family: sorted(Cost(c, p) for p, c in costs.items() if p.name == family)
        for family in FAMILIES
    }
    low = max(points[0].cost for points in ranges.values())
    high = min(points[-1].cost for points in ranges.values())
    if low > high:
        raise ValueError("no common calibration range")
    target = (low + high) / 2
    return target, {
        family: {p.policy: w for p, w in weights(points, target)}
        for family, points in ranges.items()
    }
