import unittest
from itertools import product

from analysis.applicability import prior_errors
from analysis.reconstruction import Dequeue
from analysis.replay import Replay
from analysis.report_value import event_metrics, report_values


def values(depths, reports, start, stop):
    points = [
        Dequeue(2, 2, i + 1, i, q, q if i in reports else None)
        for i, q in enumerate(depths)
    ]
    prior = prior_errors(Replay(points, [], []))
    return list(report_values(points, prior, start, stop))


class ReportValueTests(unittest.TestCase):
    def test_pre_window_reference_and_fixed_next_report(self):
        # Keep the first report outside the window. Exclude the crossing at index 6.
        self.assertEqual(
            values([4, 5, 6, 8, 3, 4, 96], {0, 2, 4, 6}, 1, 6),
            [(2, 2), (3, 1)],
        )

    def test_initialization_zero_depth_and_reversal(self):
        effects = values([0, 2, 0, 0, 0, 1, 0, 0], {0, 1, 4, 5, 7}, 0, 8)
        self.assertEqual(effects, [(2, -4), (2, 0), (1, -1), (1, 0)])
        stats = event_metrics(effects, 8)
        self.assertEqual(stats["beneficial"], 0.5)
        self.assertEqual(stats["neutral"], 0.25)
        self.assertEqual(stats["harmful"], 0.25)
        self.assertEqual(stats["immediate"], 6 / 32)
        self.assertEqual(stats["later"], -5 / 32)
        self.assertEqual(stats["gain"], 1 / 32)

    def test_empty_removal_set(self):
        with self.assertRaisesRegex(ValueError, "no removable"):
            event_metrics(values([4, 5], {0}, 0, 2), 2)

    def test_clipped_displacement_identity_for_rises_and_falls(self):
        for a, b, x, y in product(range(5), repeat=4):
            d = abs(b - a)
            sign = 1 if b >= a else -1
            predicted = sum(
                2 * min(d, max(0, sign * (q - a))) - d for q in (b, x, y)
            )
            [(now, later)] = values([a, b, x, y], {0, 1}, 1, 4)
            self.assertEqual(now + later, predicted)
