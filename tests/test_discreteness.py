import unittest

from analysis.applicability import prior_errors, split_window
from analysis.discreteness import (
    BUDGETS,
    FAMILIES,
    SEGMENTS,
    STATES,
    alternatives,
    contrasts,
    event_metrics,
)
from analysis.frontier import Point
from analysis.reconstruction import Dequeue
from analysis.replay import Replay


class DiscretenessTests(unittest.TestCase):
    def test_reduced_mixture_uses_cost_of_best_feasible_setting(self):
        a, b, c = Point(0.75, 4, "a"), Point(0.875, 3.5, "b"), Point(1.25, 0, "c")
        plans = dict(alternatives([a, b, c], [1.0]))
        self.assertEqual(plans["cap-1.00"], [(a, 0.5), (c, 0.5)])
        self.assertEqual(plans["single-1.00"], [(b, 1.0)])
        self.assertEqual(plans["reduced-1.00"], [(a, 0.75), (c, 0.25)])

    def test_cheapest_tied_optimum_wins(self):
        a = Point(0.75, 1, "a")
        points = [Point(1, 1, "b"), a, Point(1.25, 0, "c")]
        plans = dict(alternatives(points, [1.0]))
        self.assertEqual(plans["single-1.00"], [(a, 1)])
        self.assertEqual(plans["reduced-1.00"], [(a, 1)])

    def test_joint_contributions_keep_both_denominators_and_count_records_once(self):
        # The first report precedes the window. A report at its right edge shares
        # the crossing timestamp, but leaves the crossing packet out of the score.
        depths = [4, 6, 3, 8, 11, 12]
        times = [0, 10000, 35000, 50000, 58000, 60000]
        points = [
            Dequeue(2, 2, i, t, q, q if i in (1, 4, 6) else None)
            for i, (q, t) in enumerate(zip(depths, times, strict=True), 1)
        ]
        run = Replay(points, [], [0, 0, 1, 1, 1, 2])
        crossing = Dequeue(2, 2, 7, 60000, 96, 96)
        parts = split_window(crossing, [(p, None) for p in points[1:]])
        row = event_metrics(run, prior_errors(run), parts)
        self.assertAlmostEqual(row["mae50"], 6 / 5)
        self.assertEqual(row["mae10"], 1)
        self.assertAlmostEqual(row["joint"], 1.1)
        self.assertAlmostEqual(row["first25_quiet_under"], 0.2)
        self.assertAlmostEqual(row["next15_watch_over"], 0.1)
        self.assertAlmostEqual(row["last10_watch_under"], 0.8)
        self.assertEqual(row["last10_burst_samples"], 1)
        self.assertEqual(row["last10_watch_samples"], 1)
        for segment in SEGMENTS:
            self.assertAlmostEqual(
                sum(
                    row[f"{segment}_{state}_{direction}"]
                    for state in STATES
                    for direction in ("under", "over")
                ),
                row[segment],
            )
        self.assertAlmostEqual(sum(row[k] for k in SEGMENTS), row["joint"])

    def test_empty_short_window_has_no_defined_score(self):
        with self.assertRaisesRegex(ValueError, "empty 10 ms"):
            event_metrics(None, None, dict.fromkeys(SEGMENTS, []))

    def test_symmetric_changes_sum_to_total_without_clipping_negative_terms(self):
        scores = {}
        for family, own, single in zip(FAMILIES, (5, 2), (4, 3), strict=True):
            for budget in BUDGETS:
                for name, estimate in (("cap", 1), ("reduced", own), ("single", single)):
                    scores[f"{name}-{budget:.2f}", family] = {"joint": estimate}
            scores["both-gated", family] = {"joint": 5 if family == "gated" else 3}
            scores["both-ratelevel", family] = {"joint": 2}
        changes = dict(contrasts(scores))

        def gap(step):
            return changes[step, "ratelevel"]["joint"] - changes[step, "gated"]["joint"]

        self.assertEqual(gap("sensitivity"), -1)
        self.assertEqual(gap("allocation"), -2)
        self.assertEqual(gap("unused-1.00"), -3)
        self.assertEqual(gap("discrete-1.00"), 2)
        self.assertEqual(
            gap("sensitivity") + gap("allocation") + gap("discrete-1.00"), gap("change-1.00")
        )
