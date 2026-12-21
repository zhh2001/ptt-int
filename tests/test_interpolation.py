import unittest

from analysis.interpolation import estimates, query_scores, window_loss
from analysis.reconstruction import Dequeue


def departures(depths, reports):
    # Timestamps can coincide. Interpolation uses departure order only.
    return [
        Dequeue(2, 2, i + 1, 100, q, q if i in reports else None) for i, q in enumerate(depths)
    ]


class InterpolationTests(unittest.TestCase):
    def test_pre_window_report_and_fractional_decline(self):
        points = departures([5, 4, 3, 2, 0, 0, 96], {0, 4, 6})
        self.assertEqual(list(estimates(points, 2, 6)), [(5, 2.5), (5, 1.25), (0, 0), (0, 0)])
        # The two queries see the same reconstructed values on their overlap.
        self.assertEqual(list(estimates(points, 0, 6))[2:], list(estimates(points, 2, 6)))

    def test_neither_crossing_nor_later_report_can_fill_suffix(self):
        for reports in ({0, 3}, {0, 4}, {0}):
            points = departures([90, 92, 94, 96, 98], reports)
            self.assertEqual(list(estimates(points, 1, 3)), [(90, 90), (90, 90)])
            score = window_loss(points, 1, 3)
            self.assertEqual(score["held"], 3)
            self.assertEqual(score["mae"], 3)

    def test_unreported_changes_do_not_affect_predictions(self):
        ramp = departures([0, 1, 2, 3, 4], {0, 3, 4})
        step = departures([0, 0, 0, 3, 4], {0, 3, 4})
        self.assertEqual(list(estimates(ramp, 0, 5)), list(estimates(step, 0, 5)))
        self.assertEqual(window_loss(ramp, 0, 5)["mae"], 0)
        self.assertEqual(window_loss(step, 0, 5)["mae"], 0.6)

    def test_change_contributions_keep_the_whole_window_denominator(self):
        points = departures([0, 0, 2, 3], {0, 3})
        scores = window_loss(points, 0, 4)
        self.assertEqual(scores["exact"], 0.25)
        self.assertEqual(scores["inexact"], -0.5)
        self.assertEqual(scores["mae"] - scores["held"], scores["exact"] + scores["inexact"])

    def test_requires_coverage(self):
        points = departures([0, 1], {1})
        with self.assertRaisesRegex(ValueError, "initial"):
            window_loss(points, 0, 2)
        with self.assertRaisesRegex(ValueError, "empty"):
            window_loss(points, 1, 1)

    def test_specialist_reference_uses_corresponding_decoder(self):
        shared = dict(cost=0.95, mae50=4, mae10=2, held50=3, held10=1)
        shared.update(exact50=2, exact10=1, inexact50=-1, inexact10=0)
        result = query_scores(shared, dict(mae50=2, held50=2), dict(mae10=1, held10=0))
        self.assertEqual(result["joint"], 3)
        self.assertEqual(result["extra"], 1.5)
        self.assertEqual(result["held_joint"], 2)
        self.assertEqual(result["held_extra"], 1)
        self.assertEqual(result["change"], 1)
        self.assertEqual(result["exact"], 1.5)
        self.assertEqual(result["inexact"], -0.5)
        self.assertEqual(result["cost"], 0.95)
