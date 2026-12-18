"""Weighted regression of paired pre-crossing MAE gaps with rate-specific intercepts."""

from collections import Counter, defaultdict
from math import fsum, sqrt

FEATURES = ("growth", "volatility")
EVENT = ("workload", "seed", "service_pps", "kind", "seq")
MODELS = ("rate_only", "queue")


def group(rows, *fields):
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in fields)].append(r)
    return groups


def weights(rows):
    """Give each workload equal mass even when a single seed has been held out."""
    counts = Counter(
        (r["workload"], r["seed"], r["service_pps"], r["kind"]) for r in rows
    )
    cells = Counter(k[0] for k in counts)
    return [
        1
        / (
            cells[r["workload"]]
            * counts[r["workload"], r["seed"], r["service_pps"], r["kind"]]
        )
        for r in rows
    ]


def mean(values, mass):
    return fsum(v * w for v, w in zip(values, mass, strict=True)) / fsum(mass)


def fit(rows):
    """Fit one segment. Center within service rates to eliminate their intercepts."""
    center = {}
    mass = weights(rows)
    by_rate = defaultdict(list)
    for i, row in enumerate(rows):
        by_rate[row["service_pps"]].append(i)
    for rate, indices in by_rate.items():
        local = [mass[i] for i in indices]
        center[rate] = {
            k: mean((rows[i][k] for i in indices), local) for k in (*FEATURES, "gap")
        }
    x, y, z = [
        [r[k] - center[r["service_pps"]][k] for r in rows] for k in (*FEATURES, "gap")
    ]

    def dot(a, b):
        return fsum(u * v * w for u, v, w in zip(a, b, mass, strict=True))

    xx, xy, yy, xz, yz = dot(x, x), dot(x, y), dot(y, y), dot(x, z), dot(y, z)
    det = xx * yy - xy * xy
    if det <= 1e-12 * xx * yy:
        raise ValueError("queue features are linearly dependent within rates")
    growth = (yy * xz - xy * yz) / det
    volatility = (xx * yz - xy * xz) / det
    return {
        rate: {
            "rate_only": c["gap"],
            "intercept": c["gap"] - growth * c["growth"] - volatility * c["volatility"],
            "growth": growth,
            "volatility": volatility,
        }
        for rate, c in center.items()
    }


def folds(rows, split):
    """Hold out all rates, patterns and segments for one seed or one workload."""
    for (value,), test in group(rows, split).items():
        yield value, [r for r in rows if r[split] != value], test


def validate(rows):
    coefficients, predictions = [], []
    for (mode,), data in group(rows, "mode").items():
        for split in ("full", "seed", "workload"):
            parts = [("none", data, [])] if split == "full" else folds(data, split)
            for held_out, train, test in parts:
                keys = {"mode": mode, "split": split, "held_out": held_out}
                models = {}
                for (segment,), section in group(train, "segment").items():
                    for rate, model in fit(section).items():
                        models[segment, rate] = model
                        coefficients.append(
                            {**keys, "segment": segment, "service_pps": rate, **model}
                        )
                for event, sections in group(test, *EVENT).items():
                    estimates = {"gap": 0, "rate_only": 0, "queue": 0}
                    for r in sections:
                        m = models[r["segment"], r["service_pps"]]
                        estimates["gap"] += r["gap"]
                        estimates["rate_only"] += m["rate_only"]
                        estimates["queue"] += m["intercept"] + sum(
                            m[k] * r[k] for k in FEATURES
                        )
                    predictions.append(
                        {**keys, **dict(zip(EVENT, event, strict=True)), **estimates}
                    )
    return coefficients, predictions


def validation_scores(predictions):
    """Score the sum of the three segment predictions for each held-out event."""
    for (mode, split), data in group(predictions, "mode", "split").items():
        groups = group(data, "workload")
        groups["all",] = data
        for (workload,), rows in groups.items():
            mass = weights(rows)
            for model in MODELS:
                errors = [r[model] - r["gap"] for r in rows]
                yield {
                    "mode": mode,
                    "split": split,
                    "workload": workload,
                    "model": model,
                    "events": len(rows),
                    "observed": mean((r["gap"] for r in rows), mass),
                    "estimated": mean((r[model] for r in rows), mass),
                    "mae": mean(map(abs, errors), mass),
                    "rmse": sqrt(mean((e * e for e in errors), mass)),
                }
