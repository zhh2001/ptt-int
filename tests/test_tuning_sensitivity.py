import unittest
from collections import Counter
from itertools import product

from analysis.baselines import WORKLOADS
from analysis.frontier import FAMILIES
from analysis.joint import SEEDS
from analysis.reconstruction import Dequeue
from analysis.replay import Replay
from analysis.tuning_sensitivity import (
    MODES,
    paired_scores,
    pool_rates,
    score_test,
    select_subset,
    summarize,
    tuning_sets,
)
from experiments.transfer import RATES


class TuningSensitivityTests(unittest.TestCase):
    def test_exhaustive_triples_exclude_joint_test_seeds(self):
        for name, (original, pool, _) in WORKLOADS.items():
            subsets = list(tuning_sets(name))
            self.assertEqual(len(set(subsets)), 56)
            counts = Counter(seed for triple in subsets for seed in triple)
            self.assertEqual(counts, {seed: 21 for seed in pool})
            self.assertTrue(set(counts).isdisjoint((*SEEDS[name], *original)))

    def test_subset_budget_depends_on_the_intermediate_window(self):
        runs = []
        for cost in (0.8, 0.9, 1.0):
            runs.append(
                [
                    (
                        f"{family}-{i}",
                        {50: 3 - i, 25: 1 if family == "gated" else 3 - i, 10: 3 - i},
                        b,
                    )
                    for family in FAMILIES
                    for i, b in enumerate((cost, 1.0))
                ]
            )
        rows = list(select_subset(500, runs))
        self.assertEqual(len(rows), 18)
        for row in rows:
            mode, share = row["plan"].split("-")
            self.assertIn(share, ("0", "50", "100"))
            self.assertAlmostEqual(row["budget"], 0.9 if mode == "matched" else 1.0)
            self.assertEqual(row["policy"][-1], "0" if mode == "matched" else "1")

    def test_score_test_weights_patterns_and_keeps_preceding_same_us_dequeues(self):
        queue = dict(
            event_threshold_packets=96, release_threshold_packets=64, capacity_packets=128
        )
        points = []
        for i, depth in enumerate((1, 3, 5)):
            for ts, q, sample in [(0, 0, 0), (50000, depth, None), (50000, 96, None)]:
                points.append(Dequeue(2, 2, len(points) + 1, i * 100000 + ts, q, sample))
        run = Replay(points, [4, 6], [])
        metrics = score_test(run, "aaaaaabbb", queue, 1000, ("a", "b"))
        self.assertEqual(metrics, dict(events=3, cost=1, mae50=1.75, mae10=3.5))

    def test_shared_and_separate_use_their_own_probabilities_and_costs(self):
        metrics = {
            "x": dict(mae50=2, mae10=6, cost=0.8),
            "y": dict(mae50=4, mae10=2, cost=1.2),
        }
        budgets = {("a", "matched"): 1}
        choices = {}
        for family in FAMILIES:
            choices["a", "matched", family, 0] = {"x": 1}
            choices["a", "matched", family, 100] = {"y": 1}
            choices["a", "matched", family, 50] = (
                {"x": 0.25, "y": 0.75} if family == "gated" else {"x": 1}
            )
        (row,) = paired_scores(choices, budgets, metrics)
        self.assertEqual(row["gated_joint"], 3.25)
        self.assertEqual(row["gated_separate"], 2)
        self.assertEqual(row["gated_separate_cost"], 1)
        self.assertAlmostEqual(row["cost"], -0.3)
        self.assertEqual(row["extra"], 0.75)
        self.assertEqual(row["joint"], 0.75)
        self.assertEqual(row["separate"], 0)

    def test_combine_workloads_after_pooling_rates_and_keep_original_separate(self):
        rows = [
            dict(workload=name, mode=mode, service_pps=rate, subset=subset, joint=x * rate)
            for name, mode, rate in product(WORKLOADS, MODES, RATES)
            for subset, x in [("original", 10), ("a", -1), ("b", 1)]
        ]
        with self.assertRaisesRegex(ValueError, "service rates"):
            list(pool_rates(rows[:-1]))
        rows.extend(list(pool_rates(rows)))
        overall = [r for r in summarize(rows) if r["workload"] == "all"]
        self.assertEqual(len(overall), 3)
        for r in overall:
            self.assertEqual(r["combinations"], 8)
            self.assertEqual((r["negative"], r["tied"], r["positive"]), (4, 0, 4))
            self.assertAlmostEqual(r["original"], 10 * sum(RATES) / 3)
            self.assertEqual(r["median"], 0)
            self.assertAlmostEqual(r["maximum"], sum(RATES) / 3)
