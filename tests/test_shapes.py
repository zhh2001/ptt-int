import itertools
import unittest
from collections import Counter

from analysis.budgets import TEST_SEEDS, TUNE_SEEDS
from analysis.compare import Result
from analysis.frontier import Point, calibrate, frontier, weights
from analysis.rate_control import CONFIRM_SEEDS
from analysis.replay import Policy
from analysis.shapes import by_shape, contrasts, expectation, pool_rates
from experiments.confirm import WINDOWS
from experiments.shapes import (
    CALIBRATION,
    CHANGES,
    RATES,
    SEEDS,
    SLOPES,
    ShapeTraffic,
    cells,
    phases,
)


class ShapeTests(unittest.TestCase):
    def test_schedule_and_paired_arrivals(self):
        self.assertTrue(set(SEEDS).isdisjoint(TEST_SEEDS + TUNE_SEEDS + CONFIRM_SEEDS))
        self.assertCountEqual(
            [(r["seed"], r["rate"]) for r in cells()], itertools.product(SEEDS, RATES)
        )
        self.assertTrue(
            set(CALIBRATION).isdisjoint(SEEDS + TEST_SEEDS + TUNE_SEEDS + CONFIRM_SEEDS)
        )
        reference = ShapeTraffic(SEEDS[0], 1000)
        counts = Counter((t.slope, t.turns, t.target > 96) for t in reference.trains)
        for key in itertools.product(SLOPES, CHANGES):
            self.assertEqual(counts[(*key, True)], 2)
            self.assertEqual(counts[(*key, False)], 1)
        for rate in RATES:
            traffic = ShapeTraffic(SEEDS[0], rate)
            self.assertEqual(sum(t.count for t in traffic.trains), len(traffic.arrivals))
            self.assertEqual(traffic.arrivals, sorted(traffic.arrivals))
            for (a, flow_a), (b, flow_b) in zip(reference.arrivals, traffic.arrivals, strict=True):
                self.assertEqual(flow_a, flow_b)
                self.assertAlmostEqual(a * 1000, b * rate)

    def test_middle_excursions_hold_length_and_endpoint_fixed(self):
        for slope, turns, target in itertools.product(SLOPES, CHANGES, (86, 88, 106, 108, 110)):
            first, *middle, last = phases(slope, turns, target)
            self.assertEqual(first, (144, 72))
            self.assertEqual(sum(t for t, _ in middle), 48)
            self.assertEqual(sum(d for _, d in middle), 0)
            self.assertEqual(sum(-d for _, d in middle if d < 0), 12 if turns else 0)
            self.assertEqual(last[1] / last[0], slope)
            self.assertEqual(72 + last[1], target)


class FrontierTests(unittest.TestCase):
    def test_remove_dominated_collinear_and_nonconvex_points(self):
        points = [
            Point(c, m, str(i))
            for i, (c, m) in enumerate(
                [(1, 5), (1, 4), (2, 3.8), (2.5, 2.5), (3, 2), (4, 3), (5, 1)]
            )
        ]
        self.assertEqual(frontier(reversed(points)), [points[1], points[4], points[6]])

    def test_randomization_preserves_expected_cost(self):
        a, b = Point(0.7, 0.6, "a"), Point(1.1, 0.1, "b")
        pair = weights([a, b], 0.8)
        self.assertAlmostEqual(sum(p.cost * w for p, w in pair), 0.8)
        self.assertAlmostEqual(pair[0][1], 0.75)
        self.assertEqual(weights([a, b], 1.1), [(b, 1)])
        for cap in (0.6, 1.2):
            with self.assertRaises(ValueError):
                weights([a, b], cap)
        outcomes = {a: {"mae": 0.8}, b: {"mae": 0.2}}
        self.assertAlmostEqual(expectation(outcomes, dict(pair))["mae"], 0.65)
        with self.assertRaises(ValueError):
            expectation(outcomes, {a: 0.6, b: 0.3})

    def test_calibration_uses_neighbors_at_center_of_overlap(self):
        a, b, c = [Policy("gated", (n,)) for n in range(3)]
        d, e = [Policy("ratelevel", (n,)) for n in range(2)]
        costs = {a: 0.6, b: 0.8, c: 1, d: 0.7, e: 1.1}
        target, plans = calibrate(costs)
        self.assertAlmostEqual(target, 0.85)
        self.assertEqual(set(plans["gated"]), {b, c})
        for plan in plans.values():
            self.assertAlmostEqual(sum(w * costs[p] for p, w in plan.items()), target)
        with self.assertRaises(ValueError):
            calibrate({a: 0.6, d: 0.7})

    def test_cell_cost_includes_misses_and_error_uses_crossings_only(self):
        plans, results, events, trains = {}, [], [], []
        for i, family in enumerate(("gated", "ratelevel"), 1):
            policy = Policy(family)
            plans["shared", 1, family] = {policy: 1}
            for ms in WINDOWS:
                results.append(Result(151, policy, ms, 2000, 20 * i, 1, 1, 1, i, None, None))
                events.append(
                    {
                        "kind": "1x-0",
                        "window_ms": ms,
                        "policy": family,
                        "samples": 2,
                        "burst_samples": 1,
                        "burst_sample_lead_us": 1,
                        "mae_packets": i,
                    }
                )
            for peak in (100, 88):
                trains.append(
                    {
                        "policy": family,
                        "kind": "1x-0",
                        "count": 5,
                        "extra_bytes": 10 * i,
                        "slope": 1,
                        "turns": 0,
                        "peak": peak,
                    }
                )
        rows = list(by_shape(plans, results, {"events": events, "trains": trains}, 1000, 151, 96))
        self.assertEqual(len(rows), len(WINDOWS))
        self.assertEqual(rows[0]["events"], 1)
        self.assertEqual(rows[0]["diff_cost_pct"], 1)
        self.assertEqual(rows[0]["diff_mae"], 1)
        self.assertEqual(rows[0]["depth_miss_bytes"], 20)

    def test_factor_contrasts_form_complete_seed_blocks(self):
        rows = [
            {
                "seed": seed,
                "mode": "matched",
                "budget_pct": 1,
                "window_ms": 50,
                "service_pps": rate,
                "slope": s,
                "turns": t,
                "events": 2,
                "diff_mae": seed + rate + 2 * s - t,
                "diff_cost_pct": 0,
            }
            for seed, rate, s, t in itertools.product((1, 2), RATES, SLOPES, CHANGES)
        ]
        pooled = list(pool_rates(rows))
        self.assertEqual(len(pooled), 18)
        self.assertEqual(pooled[0]["events"], 6)
        result = {
            r["contrast"]: r["change"] for r in contrasts(pooled) if r["metric"] == "diff_mae"
        }
        self.assertEqual(
            result, {"fast_minus_slow": 3, "one_minus_flat": -1, "three_minus_one": -2}
        )
        with self.assertRaises(ValueError):
            list(pool_rates(rows[:-1]))
