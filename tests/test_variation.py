import unittest
from collections import Counter

from analysis.applicability import summarize
from analysis.reconstruction import CLOCK_MASK, Dequeue
from analysis.variation import (
    Residual,
    account,
    residuals,
    scopes,
    tail_events,
    tails,
    window_shifts,
)


def event(seq=100, **fields):
    return dict(
        mode="mixture",
        workload="holds",
        seed=201,
        service_pps=500,
        kind="hold72",
        seq=seq,
        **fields
    )


class VariationTests(unittest.TestCase):
    def test_reversals_cross_window_start_and_reset_on_report(self):
        points = [
            Dequeue(2, 2, i + 1, i, q, q if i in (0, 4) else None)
            for i, q in enumerate([80, 84, 80, 78, 75, 76])
        ]
        h = residuals(points)
        self.assertEqual(h[2], Residual(0, 8, 8, 2))
        self.assertEqual(h[3], Residual(-2, 10, 8, 3))
        self.assertEqual(h[4], Residual(0, 0, 0, 0))
        self.assertEqual(h[5], Residual(1, 1, 0, 1))
        result = account(h, range(2, 6), 4)
        self.assertEqual(result["variation"], 19 / 4)
        self.assertEqual(result["canceled"], 4)
        self.assertEqual(result["age"], 1.5)
        self.assertEqual(result["samples"], 1)
        self.assertEqual(result["under"], 0.25)
        self.assertEqual(result["over"], 0.5)
        for field, total in result.items():
            self.assertEqual(
                sum(account(h, part, 4)[field] for part in ([2], [], [3, 4, 5])), total
            )
        with self.assertRaisesRegex(ValueError, "initial"):
            residuals(points[1:])

    def test_window_boundaries_wrap_and_same_microsecond(self):
        crossing = Dequeue(2, 2, 55, 0, 96, None)
        window = [
            (Dequeue(2, 2, i, (-age) & CLOCK_MASK, 90, None), None)
            for i, age in enumerate((50000, 25000, 10000, 0), 51)
        ]
        parts = dict(scopes(crossing, window))
        self.assertEqual(parts["50deq"], range(4, 54))
        self.assertEqual(parts["50ms"], range(50, 54))
        self.assertEqual(parts["first25"], [50])
        self.assertEqual(parts["next15"], [51])
        self.assertEqual(parts["last10"], [52, 53])
        with self.assertRaisesRegex(ValueError, "50 prior"):
            dict(scopes(crossing._replace(port_seq=50), window))

    def test_signed_tails_mix_after_integer_errors_and_include_zero_mass(self):
        curves = tails(
            {"a": Counter([0, 2]), "b": Counter([-3, -1])}, {"a": 0.25, "b": 0.75}
        )
        self.assertEqual(curves, {1: (0.125, 0.75), 2: (0.125, 0.375), 3: (0, 0.375)})
        rows = [
            event(segment="50ms", tails={"gated": curves, "ratelevel": {}}),
            event(101, segment="50ms", tails={"gated": {}, "ratelevel": {}}),
        ]
        summary = [
            r
            for _, events in tail_events(rows)
            for r in summarize(events)
            if r["workload"] == "all"
        ]
        self.assertEqual(len(summary), 3)
        self.assertEqual(summary[1]["gated_exact_under"], 0.0625)
        self.assertEqual(summary[1]["gated_exact_over"], 0)
        self.assertEqual(sum(r["gap"] for r in summary), -0.875)
        self.assertEqual(sum(r["exact_contribution"] for r in summary), -0.875)

    def test_shift_preserves_crossing_identity_and_sign(self):
        rows = [
            event(segment="50ms", gap=0.125),
            event(101, segment="50deq", gap=-0.25),
            event(segment="50deq", gap=-0.5),
            event(101, segment="50ms", gap=-0.75),
        ]
        self.assertEqual(
            {r["seq"]: r["gap"] for r in window_shifts(rows)}, {100: -0.625, 101: 0.5}
        )
