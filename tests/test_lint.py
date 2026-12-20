import unittest

from analysis.frontier import Point, frontier
from analysis.lint import (
    EXTENDED,
    FLOOR,
    PUBLISHED,
    Setting,
    bootstrap,
    choices,
    estimates,
    replay,
)
from analysis.reconstruction import CLOCK_MASK, Dequeue
from analysis.replay import Trace


def points(depths, start=0):
    return [
        Dequeue(2, 2, i + 1, (start + i) & CLOCK_MASK, q, None)
        for i, q in enumerate(depths)
    ]


class LintTests(unittest.TestCase):
    def test_pairing_preserves_rates_and_weights_only_feasible_cells(self):
        rows = [
            dict(workload=name, seed=seed, loss=loss)
            for seed in (1, 2)
            for name, loss in (("a", seed), ("a", -seed), ("b", 6))
        ]
        result = bootstrap(rows, lambda r: {"loss": 1}, "loss")
        for value in result.values():
            self.assertAlmostEqual(value, 1)

    def test_strict_boundary_and_reported_stream_only(self):
        # At the second departure D=4, C=2, exactly on the relative threshold.
        # On the third D=6, and the raw value 8 updates C from 2 to 5.
        result = list(estimates(points([2, 6, 8, 4]), Setting(0.5, 0.5), 100))
        self.assertEqual(
            result, [(True, 2, 2), (False, 2, 2), (True, 8, 8), (False, 5, 8)]
        )

    def test_absolute_floor_and_silence_across_timestamp_wrap(self):
        data = points([0, 2, 2, 3], CLOCK_MASK - 1)
        forced = list(estimates(data, Setting(0.5, 1 / 64, 2), 2))
        self.assertEqual(
            forced, [(True, 0, 0), (False, 0, 0), (True, 2, 2), (False, 1, 2)]
        )
        self.assertTrue(list(estimates(data, Setting(0.5, 1 / 64), 2))[1][0])
        self.assertFalse(list(estimates(data, Setting(0.5, 1), 2))[1][0])

    def test_both_hops_share_shim_and_zero_depth_costs(self):
        trace = Trace(points([0, 4, 2]), points([2, 2, 0]), 1000, 0)
        costs, ewma, hold = replay(trace, Setting(0.5, 0.25), 100, breakdown=True)
        self.assertEqual(
            costs, dict(cost=11.2, upstream=8, upstream_zero=4, downstream_zero=2)
        )
        self.assertEqual(ewma, hold)
        self.assertEqual(ewma, [0] * 3)

    def test_feasible_caps_and_no_extrapolation(self):
        self.assertEqual(len(PUBLISHED), 6)
        self.assertTrue(set(PUBLISHED).issubset(EXTENDED))
        self.assertEqual((len(EXTENDED), len(FLOOR)), (1024, 384))
        low, high = Point(0.95, 2, "a"), Point(1.05, 1, "b")
        options = [low, high, Point(1.10, 3, "c")]
        selected = dict(choices(options, frontier(options)))
        self.assertNotIn("mixture-0.90", selected)
        self.assertNotIn("single-0.90", selected)
        self.assertNotIn("mixture-1.10", selected)
        self.assertEqual(selected["single-1.10"], [(high, 1)])
        self.assertEqual(selected["single-1.00"], [(low, 1)])
        self.assertAlmostEqual(selected["mixture-1.00"][0][1], 0.5)

    def test_integer_rounds_negative_update_down_and_q8_keeps_fraction(self):
        trace = points([1, 0, 0])
        integer = list(estimates(trace, Setting(0.5, 0.5, bits=0), 100))
        fixed = list(estimates(trace, Setting(0.5, 0.5, bits=8), 100))
        self.assertEqual([x[0] for x in integer], [True, True, False])
        self.assertEqual([x[0] for x in fixed], [True, True, True])
        # With Q8 the last unit is cleared by the ninth update.
        longer = points([1] + [0] * 10)
        self.assertEqual(
            sum(a for a, _, _ in estimates(longer, Setting(0.5, 0.5, bits=8), 100)), 10
        )
        self.assertTrue(all(a for a, _, _ in estimates(longer, Setting(0.5, 0.5), 100)))
