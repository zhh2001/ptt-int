import unittest
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from analysis.calibration import CALIBRATION, PAIRS, SEEDS, measure_costs, selections
from analysis.floor import FAMILIES
from analysis.generalization import summarize
from analysis.replay import Policy
from experiments.generalization import PATTERNS
from experiments.generalization import SEEDS as PREVIOUS
from experiments.shapes import cells
from experiments.transfer import RATES


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.costs = {
            Policy(family, (i,)): cost
            for family, values in zip(
                FAMILIES,
                ((0.7, 0.95, 1.05, 1.2), (0.85, 1.0, 1.1), (0.8, 1.3), (0.9, 1.4)),
                strict=True,
            )
            for i, cost in enumerate(values)
        }

    def test_independent_schedules(self):
        self.assertTrue(set(SEEDS + CALIBRATION).isdisjoint(PREVIOUS))
        self.assertTrue(set(SEEDS).isdisjoint(CALIBRATION))
        for seeds in (SEEDS, CALIBRATION):
            self.assertCountEqual(
                [(r["seed"], r["rate"]) for r in cells(seeds)],
                [(s, r) for s in seeds for r in RATES],
            )

    def test_four_way_targets_and_neighbor_weights(self):
        groups = defaultdict(list)
        for row in selections(self.costs):
            groups[row["plan"], row["family"]].append(row)
        for name, target in (("low", 0.9), ("matched", 1.0), ("high", 1.1)):
            for family in FAMILIES:
                rows = groups[name, family]
                self.assertAlmostEqual(sum(r["probability"] for r in rows), 1)
                self.assertAlmostEqual(
                    sum(r["calibration_cost_pct"] * r["probability"] for r in rows), target
                )
                self.assertTrue(
                    all(0 < r["probability"] <= 1 and r["target_pct"] == target for r in rows)
                )
        self.assertEqual([r["policy"] for r in groups["matched", "gated"]], ["gated-1", "gated-2"])
        self.assertEqual([r["policy"] for r in groups["matched", "floor"]], ["floor-1"])

    def test_no_extrapolation(self):
        self.costs[Policy("ratelevel", (0,))] = 1.01
        with self.assertRaisesRegex(ValueError, "outside common"):
            list(selections(self.costs))

    def test_cost_only_replay(self):
        online = Policy("floor", (1,))
        other = Policy("gated", (2,))
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            (root / "config.yaml").write_text("{}")
            for rate in RATES:
                (root / str(rate)).mkdir()
                (root / str(rate) / "config.yaml").write_text("{}")

            def stub(name, result):
                return stack.enter_context(
                    patch("analysis.calibration." + name, return_value=result)
                )

            stub(
                "load_plans", {r: {"a": {online: 1}, "b": {online: 0.2, other: 0.8}} for r in RATES}
            )
            stub("online_policy", online)
            stub("sampler_config", {})
            stub("load_trace", SimpleNamespace(original_bytes=4000))
            replay = stub("replay", SimpleNamespace(extra_bytes=[0, 20, 20]))
            costs = measure_costs(root, CALIBRATION)
            self.assertEqual(costs, {r: {online: 1, other: 1} for r in RATES})
            self.assertEqual(replay.call_count, 2 * len(RATES) * len(CALIBRATION))
            for call in replay.call_args_list:
                self.assertEqual(call.kwargs["verify"], call.args[1] == online)

    def test_paired_error_and_cost_signs(self):
        rows = []
        for seed in SEEDS:
            for i, family in enumerate(FAMILIES):
                for kind in PATTERNS:
                    rows.append(
                        {
                            "service_pps": "all",
                            "plan": "matched",
                            "family": family,
                            "kind": kind,
                            "seed": seed,
                            "events": 4,
                            "mae50": seed + i,
                            "cost": seed - i,
                        }
                    )
        tables = summarize(rows, seeds=SEEDS, pairs=PAIRS)
        for name, sign in (("differences", 1), ("cost_gaps", -1)):
            means = [r for r in tables[name] if r["kind"] == "mean"]
            self.assertEqual([(r["first"], r["second"]) for r in means], list(PAIRS))
            for r in means:
                delta = sign * (FAMILIES.index(r["first"]) - FAMILIES.index(r["second"]))
                self.assertEqual((r["difference"], r["lo95"], r["hi95"]), (delta, delta, delta))
