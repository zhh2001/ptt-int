import unittest

from analysis.floor import FAMILIES
from analysis.frontier import Point
from analysis.retune import SEEDS, retuning_gains, selections
from experiments.fanin import CALIBRATION, KINDS
from experiments.fanin import SEEDS as PREVIOUS
from experiments.shapes import cells
from experiments.transfer import RATES


class RetuneTests(unittest.TestCase):
    def test_new_seeds_cover_every_rate(self):
        self.assertTrue(set(SEEDS).isdisjoint(CALIBRATION + PREVIOUS))
        self.assertCountEqual(
            [(r["seed"], r["rate"]) for r in cells(SEEDS)], [(s, r) for s in SEEDS for r in RATES]
        )

    def test_single_winner_can_lie_above_the_hull(self):
        points = {
            f: [Point(0.8, 1, "low"), Point(0.96, 0.9, "best single"), Point(1.2, 0.2, "high")]
            for f in FAMILIES
        }
        selected = {(plan, f): (cap, pair) for plan, f, cap, pair in selections(points, 1.1)}
        for f in FAMILIES:
            self.assertEqual(selected["single", f], (1, [(points[f][1], 1)]))
            for plan, target in (("matched", 1), ("prior-budget", 1.1)):
                cap, pair = selected[plan, f]
                self.assertEqual(target, cap)
                self.assertEqual([p.label for p, w in pair], ["low", "high"])
                self.assertAlmostEqual(sum(w * p.cost for p, w in pair), target)
                self.assertAlmostEqual(sum(w for p, w in pair), 1)

    def test_overlap_uses_efficient_cost_ranges(self):
        points = {f: [Point(0.75, 2, "a"), Point(1.25, 0.2, "b")] for f in FAMILIES}
        points["floor"] = [Point(0.8, 1, "c"), Point(0.98, 0.5, "d"), Point(1.2, 0.7, "dominated")]
        for plan, f, cap, pair in selections(points, 0.9):
            if plan == "matched":
                self.assertEqual(cap, 0.98)
        points["ratelevel"] = [Point(1.02, 1, "e"), Point(1.3, 0.4, "f")]
        with self.assertRaisesRegex(ValueError, "no shared"):
            list(selections(points, 1.1))
        points["floor"] = points["gated"]
        for plan, f, cap, pair in selections(points, 1.1):
            if plan == "matched":
                self.assertEqual(cap, 1.02)

    def test_cost_only_comparison_pairs_seeds_and_patterns(self):
        rows = []
        for seed in SEEDS:
            for i, kind in enumerate(KINDS):
                for plan, change in (("cost-only", 1), ("prior-budget", 0), ("single", 100)):
                    rows.append(
                        {
                            "service_pps": "all",
                            "family": "gated",
                            "seed": seed,
                            "kind": kind,
                            "plan": plan,
                            "mae50": seed + change * i,
                            "cost": seed - 2 * change,
                        }
                    )
        stats = list(retuning_gains(reversed(rows)))
        self.assertEqual(len(stats), 2)
        for row in stats:
            expected = {"mae50": 1, "cost": -2}[row["metric"]]
            self.assertEqual((row["difference"], row["lo95"], row["hi95"]), (expected,) * 3)
