import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean

from analysis.baselines import WORKLOADS, aggregate
from analysis.compare import write_csv
from analysis.frontier import FAMILIES, Point
from analysis.joint import (
    SEEDS,
    SHARES,
    assignments,
    choices,
    loss,
    score_queries,
    selections,
    with_share,
)
from analysis.window_tuning import choose
from experiments.joint import schedule
from experiments.transfer import RATES


class JointTests(unittest.TestCase):
    def test_schedule_balances_deployments_and_uses_fresh_seeds(self):
        runs = list(schedule())
        self.assertEqual(runs, list(schedule()))
        self.assertEqual(len(runs), 72)
        self.assertEqual({r["run"] for r in runs}, set(range(1, 73)))
        counts = Counter((r["workload"], r["service_pps"], r["family"]) for r in runs)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_csv(root / "schedule.csv", runs)
            groups = assignments(root)
            for workload, seeds in SEEDS.items():
                tune, test, _ = WORKLOADS[workload]
                self.assertTrue(set(seeds).isdisjoint((*tune, *test)))
                for rate in RATES:
                    for family in FAMILIES:
                        self.assertEqual(counts[workload, rate, family], 4)
                        self.assertEqual(len(groups[workload, rate, family]), 4)
            write_csv(root / "schedule.csv", runs[:-1])
            with self.assertRaisesRegex(ValueError, "incomplete schedule"):
                assignments(root)

    def test_joint_tuning_can_select_a_setting_neither_endpoint_prefers(self):
        points = {
            50: [Point(1, 0, "a"), Point(1, 0.4, "b"), Point(1, 1, "c")],
            10: [Point(1, 1, "a"), Point(1, 0.4, "b"), Point(1, 0, "c")],
        }
        for share, label in [(0, "a"), (50, "b"), (100, "c")]:
            for _, _, pair in choices(points, 1, share):
                self.assertEqual(pair[0][0].label, label)
        points[10].reverse()
        with self.assertRaisesRegex(ValueError, "same reports"):
            list(choices(points, 1, 50))

    def test_matched_budget_and_endpoints_reproduce_window_tuning(self):
        scores = {}
        for rate in RATES:
            for family in FAMILIES:
                for ms in (10, 25, 50):
                    plateau = ms == 25 and family == "gated"
                    scores[rate, ms, family] = [
                        Point(0.8, 1, "a"),
                        Point(0.9, 0 if plateau else 0.6, "b"),
                        Point(1.2, 0, "c"),
                    ]
        rows = list(selections(scores))
        for rate in RATES:
            points = {(m, f): v for (r, m, f), v in scores.items() if r == rate}
            expected = list(choose(points))
            for share, ms in [(0, 50), (100, 10)]:
                for mode in ("matched", "cap", "single"):
                    original = [
                        dict(r, plan=f"{mode}-{share}", service_pps=rate)
                        for r in expected
                        if r["plan"] == f"{mode}-{ms}"
                    ]
                    current = [
                        r
                        for r in rows
                        if r["plan"] == f"{mode}-{share}" and r["service_pps"] == rate
                    ]
                    self.assertEqual(original, current)
        costs = defaultdict(float)
        for row in rows:
            if row["plan"].startswith("matched-"):
                costs[row["service_pps"], row["plan"], row["family"]] += (
                    row["probability"] * row["tune_cost"]
                )
        self.assertEqual(len(costs), len(RATES) * len(FAMILIES) * len(SHARES))
        for cost in costs.values():
            self.assertAlmostEqual(cost, 0.9)

    def test_separate_reference_stays_within_seed_mode_and_family(self):
        rows = []
        for seed in (1, 2):
            for mode in ("single", "matched"):
                scale = seed if mode == "single" else 3 * seed
                for family in FAMILIES:
                    factor = scale if family == "gated" else 10 * scale
                    for share, long, short in [(0, 1, 5), (30, 2, 1), (100, 8, 0.5)]:
                        rows.append(
                            dict(
                                plan=f"{mode}-{share}",
                                seed=seed,
                                kind="test",
                                service_pps=500,
                                family=family,
                                mae50=factor * long,
                                mae10=factor * short,
                            )
                        )
        score_queries(rows)
        for r in rows:
            if r["plan"].endswith("-30"):
                self.assertAlmostEqual(r["joint"], 1.7 * r["mae10"])
                self.assertAlmostEqual(r["separate"], 0.85 * r["mae10"])
                self.assertAlmostEqual(r["extra"], r["joint"] - r["separate"])
            else:
                self.assertEqual(r["extra"], 0)

    def test_extra_error_on_test_can_be_negative(self):
        rows = [
            dict(
                plan=f"cap-{share}",
                family="gated",
                seed=296,
                service_pps=500,
                kind="rise",
                mae50=long,
                mae10=short,
            )
            for share, long, short in [(0, 2, 3), (50, 1, 1), (100, 4, 2)]
        ]
        score_queries(rows)
        result = list(with_share(rows))
        self.assertEqual([r["short_query_pct"] for r in result], [0, 50, 100])
        self.assertEqual([r["extra"] for r in result], [0, -1, 0])

    def test_bootstrap_pairs_new_seeds_across_query_windows(self):
        scores = {}
        for name, seeds in SEEDS.items():
            scores[name] = [
                dict(
                    plan="matched-50",
                    family=family,
                    service_pps="all",
                    seed=seed,
                    kind="test",
                    mae50=seed,
                    cost=1,
                    joint=loss(seed, seed + shift, 50),
                )
                for seed in seeds
                for family, shift in (("gated", 0), ("ratelevel", -2))
            ]
        means, gaps = aggregate(scores, test_seeds=SEEDS, extra_metrics=["joint"])
        self.assertEqual(means[0]["joint"], fmean(fmean(seeds) for seeds in SEEDS.values()))
        for row in gaps:
            if row["metric"] == "joint":
                self.assertEqual([row[k] for k in ("difference", "lo95", "hi95")], [-1] * 3)
