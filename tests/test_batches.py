import csv
import tempfile
import unittest
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path

from analysis.batches import best, freeze, pooled, single_selections
from analysis.compare import write_csv
from analysis.floor import FAMILIES
from analysis.frontier import Point
from analysis.retune import SEEDS as OLD_TEST
from experiments.batches import CALIBRATION, KINDS, SEEDS, BatchTraffic, arrivals
from experiments.fanin import ACTIVE, DRAIN, FLOWS
from experiments.transfer import RATES


class BatchTests(unittest.TestCase):
    def test_paired_flows_and_partial_batches(self):
        for total in (160, 188, 192):
            counts, background = [], []
            for kind, limit in KINDS.items():
                offsets = arrivals(kind, 241, 0, total)
                counts.append(Counter(f for _, f in offsets))
                bg = [t for t, f in offsets if f == FLOWS]
                background.append(bg)
                self.assertEqual([int(t // 4) for t in bg], list(range((ACTIVE + DRAIN) // 4)))
                self.assertEqual(len(offsets), total + len(bg))
                for flow in range(FLOWS):
                    times = [t for t, f in offsets if f == flow]
                    first = 0
                    for time, group in groupby(times):
                        size = len(list(group))
                        self.assertEqual(size, min(limit, len(times) - first))
                        self.assertLessEqual(first, time * len(times) / ACTIVE)
                        first += size
                        self.assertLess(time * len(times) / ACTIVE, first)
            self.assertEqual(counts, [counts[0]] * 3)
            self.assertEqual(background, [background[0]] * 3)

    def test_schedule_pairing(self):
        self.assertTrue(set(CALIBRATION + SEEDS).isdisjoint(OLD_TEST))
        self.assertTrue(set(CALIBRATION).isdisjoint(SEEDS))
        for seed in CALIBRATION + SEEDS:
            a, b, c = (BatchTraffic(seed, r) for r in RATES)
            self.assertEqual(a.arrivals, sorted(a.arrivals))
            self.assertEqual([(t / 2, f) for t, f in a.arrivals], b.arrivals)
            self.assertEqual([(t / 4, f) for t, f in a.arrivals], c.arrivals)
            slots = defaultdict(list)
            for e in a.trains:
                slots[e.slot].append(e)
                self.assertIn(e.foreground, (188, 192) if e.slot < 4 else (160,))
            self.assertEqual(len(slots), 6)
            for episodes in slots.values():
                self.assertCountEqual((e.kind for e in episodes), KINDS)
                self.assertEqual(len({e.count for e in episodes}), 1)

    def test_source_pooling_pairs_labels(self):
        a = [Point(0.75, 0.4, "a"), Point(1.125, 0.25, "b")]
        b = [Point(0.875, 0.75, "b"), Point(0.5, 0.6, "a")]
        points = list(pooled(a, b))
        self.assertEqual(points, [Point(0.625, 0.5, "a"), Point(1, 0.5, "b")])
        self.assertEqual(best(points).label, "a")
        with self.assertRaisesRegex(ValueError, "grids differ"):
            list(pooled(a, b[:1]))

    def test_single_calibration_uses_source_error_on_all_target_feasible_candidates(self):
        source = [Point(0.8, 3, "a"), Point(0.9, 2, "b"), Point(1.1, 1.5, "c")]
        target = [Point(0.9, 2, "a"), Point(1.0, 3, "b"), Point(1.1, 1, "c")]
        calibrated, local = single_selections(source, target)
        self.assertEqual(calibrated.label, "b")
        self.assertEqual(local.label, "a")
        target[2] = Point(0.99, 5, "c")
        self.assertEqual(single_selections(source, target)[0].label, "c")

    def test_freeze_retains_source_and_separates_mixture_from_single(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            frozen = [
                {
                    "service_pps": "500",
                    "plan": "transfer",
                    "family": "gated",
                    "target_pct": "1.0",
                    "policy": "gated-a",
                    "probability": "1.0",
                    "selection_cost": "1.0",
                }
            ]
            write_csv(source / "plans.csv", frozen)
            for folder, errors in ((source, (1, 2)), (root, (3, 1))):
                write_csv(
                    folder / "tuning.csv",
                    (
                        {"service_pps": r, "policy": f"{f}-{label}", "mae": mae, "cost": cost}
                        for r in RATES
                        for f in FAMILIES
                        for label, mae, cost in (
                            ("a", errors[0], 1.0),
                            ("b", errors[1], 0.8),
                            ("c", 0.25, 1.2),
                        )
                    ),
                )
            freeze(root)
            with (root / "plans.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(rows[:1], frozen)
        for rate in RATES:
            for family in FAMILIES:
                subset = [
                    r for r in rows[1:] if r["service_pps"] == str(rate) and r["family"] == family
                ]
                selected = {
                    r["plan"]: r["policy"] for r in subset if r["plan"].startswith("single-")
                }
                self.assertEqual(
                    selected, {"single-calibrated": family + "-a", "single-local": family + "-b"}
                )
                for mode in ("calibrated", "local"):
                    mix = [r for r in subset if r["plan"] == mode]
                    self.assertAlmostEqual(sum(float(r["probability"]) for r in mix), 1)
                    self.assertAlmostEqual(
                        sum(float(r["probability"]) * float(r["selection_cost"]) for r in mix), 1
                    )
