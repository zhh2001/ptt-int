import unittest
from itertools import product

from analysis.frontier import Point
from analysis.shared_settings import (
    FAMILIES,
    RATES,
    SEEDS,
    overhead,
    pairs,
    select,
    source_choices,
    summary_cells,
    trace_means,
)


class SharedSettingsTests(unittest.TestCase):
    def test_mean_cap_can_admit_a_setting_over_budget_on_one_source(self):
        # The two source grids have different label orders.
        grids = [
            {"a": Point(1.1, 0, "a"), "b": Point(1, 1, "b")},
            {"b": Point(0.6, 0.2, "b"), "a": Point(0.9, 0.4, "a")},
        ]
        strict = select(grids, mean_cap=False)
        self.assertEqual(strict["policy"], "b")
        self.assertEqual(strict["feasible"], 1)
        self.assertAlmostEqual(strict["tune_mae"], 0.6)
        mean = select(grids, mean_cap=True)
        self.assertEqual(mean["policy"], "a")
        self.assertEqual(mean["tune_cost"], 1)
        self.assertEqual(mean["max_tune_cost"], 1.1)
        self.assertEqual(mean["feasible"], 2)
        del grids[1]["b"]
        with self.assertRaises(ValueError):
            select(grids, mean_cap=True)

    def test_joint_ties_use_cost_then_label(self):
        grid = {k: Point(c, 0, k) for k, c in (("b", 0.9), ("a", 1), ("c", 0.9))}
        self.assertEqual(select([grid], mean_cap=False)["policy"], "b")
        with self.assertRaises(ValueError):
            select([{"a": Point(1.1, 0, "a")}], mean_cap=False)

    def test_heldout_workload_affects_neither_cap_nor_objective(self):
        grid = {}
        for w, rate, f in product(SEEDS, RATES, FAMILIES):
            grid[w, rate, f] = {
                "a": Point(1.4 if w == "holds" else 1, 0, "a"),
                "b": Point(1, 0.1, "b"),
                "c": Point(1, 0.3 if w == "holds" else 0.05, "c"),
            }
        rows = list(source_choices(grid))
        for mode in ("shared", "shared_mean"):
            shared = [r for r in rows if r["mode"] == mode]
            self.assertEqual({r["workload"] for r in shared}, {*SEEDS, "mawi"})
            self.assertEqual({r["policy"] for r in shared}, {"b"})
        held = [r for r in rows if r["mode"] == "heldout"]
        self.assertEqual({r["workload"] for r in held}, set(SEEDS))
        for r in held:
            self.assertNotIn(r["workload"], r["sources"].split("+"))
            self.assertEqual(r["policy"], "a" if r["workload"] == "holds" else "b")
        # Even a feasible setting must ignore the held-out error.
        for (w, _, _), points in grid.items():
            if w == "holds":
                points["a"] = Point(1, 1, "a")
        for r in source_choices(grid):
            if r["mode"] == "heldout" and r["workload"] == "holds":
                self.assertEqual(r["policy"], "a")

    def test_gap_change_pairs_both_traces_and_counts_overruns_before_averaging(self):
        cell = {"workload": "holds", "service_pps": 500}
        plans, traces = [], []
        for family, mode in product(FAMILIES, ("local", "shared")):
            policy = family + mode
            plans.append(dict(cell, family=family, mode=mode, policy=policy))
            shift = (4 if family == "instant" else 2) if mode == "shared" else 0
            for i, deployed in enumerate(FAMILIES):
                traces.append(
                    dict(
                        cell,
                        seed=1,
                        deployed=deployed,
                        policy=policy,
                        mae50=2 * i + shift,
                        mae10=1,
                        cost=0.75 + i / 2,
                    )
                )
        rows = list(pairs(plans, traces))
        shared = next(r for r in rows if r["mode"] == "shared")
        self.assertEqual(shared["prompt_joint"], 2)
        self.assertEqual(shared["instant_joint"], 3)
        self.assertEqual(shared["change_mae50"], 2)
        self.assertEqual(shared["change_mae10"], 0)
        self.assertEqual(shared["change_joint"], 1)
        for r in overhead(rows):
            self.assertEqual((r["over"], r["traces"], r["cells_over"]), (1, 2, 0))
        with self.assertRaises(ValueError):
            list(pairs(plans, traces[1:]))

    def test_mawi_has_one_trace_per_date_and_rate(self):
        row = {"cost": 1, "mae10": 0, "mae50": 1}
        self.assertEqual(trace_means([row], True)["joint"], 0.5)
        with self.assertRaises(ValueError):
            trace_means([row, row], True)

    def test_only_synthetic_results_have_cross_family_means(self):
        def sizes(names):
            rows = [
                {"workload": w, "service_pps": rate, "mode": "shared"}
                for w, rate in product(names, RATES)
            ]
            return {(w, r): len(data) for _, w, r, data in summary_cells(rows)}

        synthetic = sizes(SEEDS)
        self.assertEqual(synthetic["all", "all"], 9)
        self.assertEqual(synthetic["all", 500], 3)
        self.assertEqual(synthetic["fanin", "all"], 3)
        public = sizes(["mawi"])
        self.assertEqual(public["mawi", "all"], 3)
        self.assertEqual(len(public), 4)
