import random
import unittest
from collections import defaultdict

from analysis.floor import FAMILIES
from analysis.floor import SEEDS as FLOOR_SEEDS
from analysis.generalization import estimates, pattern_metrics, pooled, summarize
from experiments.generalization import (
    DRAIN,
    HOLD,
    PATTERNS,
    SEEDS,
    PairedTraffic,
    arrivals,
    phases,
)
from experiments.shapes import cells
from experiments.transfer import RATES


class GeneralizationTests(unittest.TestCase):
    def test_matched_phases_and_background(self):
        for target in (88, 104, 108):
            background = None
            for kind, depth in PATTERNS.items():
                points = arrivals(kind, target, random.Random(17))
                times = [t for t, secondary in points if secondary]
                if background is None:
                    background = times
                self.assertEqual(times, background)
                self.assertEqual(len(points), 2 * target + HOLD + DRAIN // 4)
                start = 0
                for length, change in phases(kind, target):
                    self.assertEqual(
                        sum(start <= t < start + length for t, _ in points), length + change
                    )
                    if depth:
                        if change == 0:
                            self.assertEqual((start, length), (depth, 48))
                        else:
                            self.assertEqual(length, change)
                    start += length
                self.assertEqual(start, target + HOLD)
                self.assertTrue(all(secondary for t, secondary in points if t >= start))

    def test_random_order_pairing_and_rate_scaling(self):
        self.assertTrue(set(SEEDS).isdisjoint(FLOOR_SEEDS))
        self.assertCountEqual(
            [(c["seed"], c["rate"]) for c in cells(SEEDS)], [(s, r) for s in SEEDS for r in RATES]
        )
        orders = set()
        for seed in SEEDS:
            traffic = PairedTraffic(seed, 500)
            slots = defaultdict(list)
            for t in traffic.trains:
                slots[t.slot].append(t)
                self.assertEqual(t.target > 96, t.slot < 4)
            self.assertEqual(len(slots), 6)
            for group in slots.values():
                self.assertCountEqual([t.kind for t in group], PATTERNS.keys())
                self.assertEqual(len({(t.target, t.count) for t in group}), 1)
            orders.add(tuple(t.kind for t in traffic.trains))
            self.assertEqual(
                [(t / 4, b) for t, b in traffic.arrivals], PairedTraffic(seed, 2000).arrivals
            )
        self.assertGreater(len(orders), 1)

    def test_count_all_bytes_and_average_events(self):
        events = []
        for seq, n, err in [(110, 10, 1), (190, 20, 3)]:
            for ms in (10, 25, 50):
                events.append(
                    {
                        "seq": seq,
                        "window_ms": ms,
                        "points": n,
                        "covered_points": n,
                        "mae_packets": err,
                        "absolute_error_sum": err * n,
                        "high_depth_error_sum": 0,
                        "high_depth_points": 0,
                        "samples": 3,
                        "burst_samples": 1,
                    }
                )
        trains = [
            {"peak": peak, "extra_bytes": cost} for peak, cost in [(100, 20), (98, 40), (88, 12)]
        ]
        metrics = pattern_metrics(events, trains, 3600, 96)
        self.assertEqual((metrics["mae50"], metrics["cost"], metrics["miss_bytes"]), (2, 2, 12))
        events[-1]["covered_points"] -= 1
        with self.assertRaises(ValueError):
            pattern_metrics(events, trains, 3600, 96)

    def test_reselect_worst_after_resampling_seeds(self):
        group = {
            kind: [{"mae50": v} for v in values]
            for kind, values in zip(PATTERNS, ((0, 6), (4, 0), (1, 1), (1, 1)), strict=True)
        }
        data = estimates(group, [(0, 0), (1, 1)])
        self.assertEqual(data["worst"], [3, 4, 6])
        self.assertEqual(data["mean"], [1.75, 1.5, 2])

    def test_paired_shifts_and_worst_difference(self):
        rows = []
        for rate in RATES:
            for seed in reversed(SEEDS):
                for family in FAMILIES:
                    for kind in PATTERNS:
                        extra = (
                            2 * (kind == "hold48") if family == "floor" else 3 * (kind == "hold84")
                        )
                        rows.append(
                            {
                                "service_pps": rate,
                                "plan": "frozen",
                                "family": family,
                                "kind": kind,
                                "seed": seed,
                                "mae50": rate + seed + extra,
                                "events": 4,
                                "cost": rate / 1000,
                            }
                        )
        data = summarize(list(pooled(rows)))
        self.assertAlmostEqual(data["summary"][0]["cost"], 7 / 6)
        for row in data["differences"]:
            if row["kind"] == "worst":
                self.assertEqual((row["difference"], row["lo95"], row["hi95"]), (1, 1, 1))
        shift = next(r for r in data["shifts"] if r["family"] == "floor" and r["kind"] == "hold48")
        self.assertEqual((shift["difference"], shift["lo95"], shift["hi95"]), (2, 2, 2))
