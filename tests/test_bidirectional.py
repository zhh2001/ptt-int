import unittest
from collections import defaultdict

from analysis.bidirectional import penalties, selections
from analysis.floor import FAMILIES
from analysis.frontier import Point


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.source = {
            f: [Point(0.8, 4, "a"), Point(1.0, 3.5, "b"), Point(1.2, 2, "c")] for f in FAMILIES
        }
        self.target = {
            f: [Point(1.3, 1, "a"), Point(1.0, 1.5, "b"), Point(0.9, 3, "c")] for f in FAMILIES
        }

    def test_cost_only_reorders_vertices_and_excludes_source_nonvertices(self):
        chosen = defaultdict(dict)
        for r in selections(self.source, self.target):
            if r["family"] == "gated":
                chosen[r["plan"]][r["policy"]] = r["probability"]
        self.assertEqual(chosen["transfer"], {"a": 0.5, "c": 0.5})
        self.assertEqual(chosen["local"], {"b": 1.0})
        self.assertAlmostEqual(chosen["calibrated"]["c"], 0.75)
        self.assertAlmostEqual(chosen["calibrated"]["a"], 0.25)
        self.assertNotIn("b", chosen["calibrated"])

    def test_target_error_only_affects_local_search(self):
        def external():
            return [r for r in selections(self.source, self.target) if r["plan"] != "local"]

        original = external()
        self.target["floor"][1] = Point(1.0, 7, "b")
        self.assertEqual(external(), original)

    def test_shared_range_and_no_extrapolation(self):
        self.target["gated"][2] = Point(1.05, 3, "c")
        for r in selections(self.source, self.target):
            self.assertEqual(r["target_pct"], 1 if r["plan"] == "transfer" else 1.05)
        self.target["floor"][0] = Point(0.98, 1, "a")
        with self.assertRaisesRegex(ValueError, "no shared"):
            list(selections(self.source, self.target))

    def test_paired_penalties_reselect_worst_pattern_per_draw(self):
        rows = []
        for family in FAMILIES:
            for plan in ("transfer", "calibrated", "local"):
                for seed in (1, 2):
                    for kind in (1, 2):
                        # The two seeds have opposite worst patterns after transfer.
                        shift = 0 if plan == "local" else 4 * (seed == kind)
                        rows.append(
                            {
                                "service_pps": "all",
                                "family": family,
                                "plan": plan,
                                "kind": kind,
                                "seed": seed,
                                "mae50": 1 + shift + (family == "ratelevel"),
                                "cost": seed,
                            }
                        )
        stats = list(penalties(reversed(rows), (1, 2)))
        for r in stats:
            expected = 0 if r["second"] or r["metric"] == "cost" else 2
            self.assertEqual(r["difference"], expected)
            self.assertEqual(r["lo95"], expected)
            self.assertEqual(r["hi95"], 4 if expected and r["metric"] == "worst" else expected)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            list(penalties(rows[:-1], (1, 2)))
