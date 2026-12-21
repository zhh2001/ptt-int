import unittest
from itertools import product
from statistics import fmean

from analysis.queue_queries import contrasts, run_scores, split_levels, threshold_scores
from analysis.reconstruction import Dequeue
from experiments.transfer import RATES


class QueueQueryTests(unittest.TestCase):
    def test_every_integer_threshold_disagreement_counts_once(self):
        for q, estimate in product((0, 63, 64, 95, 96, 128), repeat=2):
            values = dict(threshold_scores([(q, estimate)], 128))
            self.assertEqual(sum(r["wrong"] for r in values.values()), abs(q - estimate))
            for t, row in values.items():
                self.assertEqual(row["actual"], q >= t)
                self.assertEqual(row["estimated"], estimate >= t)
                self.assertEqual(row["miss"], estimate < t <= q)
                self.assertEqual(row["false_high"], q < t <= estimate)

    def test_share_error_allows_cancellation_within_an_event(self):
        pairs = [(65, 62), (63, 64), (65, 66), (1, 1)]
        row = dict(threshold_scores(pairs, 128))[64]
        self.assertEqual(row["miss"], 0.25)
        self.assertEqual(row["false_high"], 0.25)
        self.assertEqual(row["wrong"], 0.5)
        self.assertEqual(row["share_error"], 0)
        self.assertEqual(row["actual"], row["estimated"])

    def test_window_uses_prior_report_and_excludes_crossing(self):
        queue = dict(
            capacity_packets=128, event_threshold_packets=96, release_threshold_packets=64
        )
        points = [
            Dequeue(2, 2, i + 1, *v)
            for i, v in enumerate(
                [
                    (0, 63, 63),
                    (10000, 64, None),
                    (60000, 64, None),
                    (60000, 96, 96),
                    (110000, 65, 65),
                    (120000, 60, None),
                    (130000, 96, 96),
                ]
            )
        ]
        scores, n = run_scores(points, "aaaabbb", ("a", "b"), queue)
        self.assertEqual(n, 2)
        self.assertEqual(scores[50, 64]["miss"], 0.5)
        self.assertEqual(scores[50, 64]["false_high"], 0.25)
        self.assertEqual(scores[50, 64]["share_error"], 0.75)
        self.assertEqual(scores[10, 64]["share_error"], 1)
        self.assertEqual(scores["joint", 64]["wrong"], 0.875)
        self.assertEqual(scores["joint", 96]["wrong"], 0)

    def test_range_split_preserves_errors_at_or_above_crossing(self):
        rows = [
            dict(
                study="test",
                workload="w",
                seed=1,
                service_pps=500,
                family="gated",
                window_ms=50,
                threshold=t,
                wrong=e,
            )
            for t, e in [(63, 0.1), (64, 0.2), (95, 0.3), (96, 0.4)]
        ]
        (r,) = split_levels(rows, 64, 96)
        self.assertEqual((r["lower"], r["upper"], r["remaining"], r["mae"]), (0.1, 0.5, 0.4, 1))

    def test_pair_complete_seeds_and_resample_workloads_separately(self):
        samples = {"a": [[1, 1], [2, 2]] * 2500, "b": [[2, 2], [1, 1]] * 2500}
        rows = [
            dict(
                workload=name,
                seed=s,
                service_pps=rate,
                family=f,
                wrong=rate / 1000 * s if f == "ratelevel" else 0,
            )
            for name, s, rate, f in product(samples, (1, 2), RATES, ("gated", "ratelevel"))
        ]
        a, b, overall = contrasts(rows, samples, ("wrong",), ("wrong",))
        for r in (a, b):
            self.assertAlmostEqual(r["lo95"], fmean(RATES) / 1000)
            self.assertAlmostEqual(r["hi95"], 2 * fmean(RATES) / 1000)
        self.assertAlmostEqual(overall["lo95"], overall["hi95"])
        self.assertAlmostEqual(overall["difference"], 1.75)
        with self.assertRaisesRegex(ValueError, "one run per rate"):
            list(contrasts(rows[:-1], samples, ("wrong",), ("wrong",)))
