import copy
import unittest

import yaml

from analysis.compare import Result
from analysis.reconstruction import Dequeue
from analysis.recovery import TEST_SEEDS, grid, seed_means, variants
from analysis.replay import Policy, Sampler, online_policy
from control.generate_p4_params import ROOT, parameters
from experiments.stress import TEST_SEEDS as STRESS_TEST_SEEDS
from experiments.stress import TUNE_SEEDS


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        change = self.cfg["change"]
        change["low_fall_packets"] = change.pop("fall_packets")

    def test_limit_is_optional_and_excludes_global_fall_override(self):
        params = parameters(self.cfg)
        self.assertEqual(params["CHANGE_LOW_FALL"], 8)
        self.assertNotIn("CHANGE_FALL", params)
        for key, value in (
            ("low_fall_packets", 2),
            ("low_fall_packets", 129),
            ("low_fall_packets", True),
            ("fall_packets", 8),
        ):
            cfg = copy.deepcopy(self.cfg)
            cfg["change"][key] = value
            with self.assertRaises(ValueError):
                parameters(cfg)

    def test_shared_rise_limits_and_counterfactuals(self):
        self.assertTrue(set(TEST_SEEDS).isdisjoint(STRESS_TEST_SEEDS + TUNE_SEEDS))
        policies = set(grid(self.cfg))
        self.assertIn(online_policy(self.cfg), policies)
        for family in ("gated", "levelgated"):
            gates = {p.args[2:] for p in policies if p.name == family}
            self.assertEqual(gates, {(q, 2, 8) for q in (3, 4, 6, 8)})
            for policy in policies:
                if policy.name == family:
                    self.assertTrue(set(variants(policy)) <= policies)

    def test_both_triggers_use_current_release_threshold(self):
        self.cfg["queue"]["release_threshold_packets"] = 70
        points = [
            Dequeue(2, 2, i + 1, 5000 + i if i else 0, q, None)
            for i, q in enumerate([0, 98, 71, 70, 69, 63, 62, 63])
        ]

        def decisions(p):
            sampler = Sampler(p, self.cfg)
            return [sampler.step(point) for point in points]

        for policy in (online_policy(self.cfg), Policy("levelgated", (40, 80, 3, 2, 8))):
            gated, fixed, symmetric = variants(policy)
            self.assertEqual(decisions(gated), [True, True, True, True, False, False, True, True])
            self.assertEqual(decisions(fixed), [True, True, True, False, False, True, False, False])
            self.assertEqual(decisions(symmetric), [True] * 8)

    def test_pooling_weights_workload_errors_equally_and_adds_link_bytes(self):
        row = Result(81, online_policy(self.cfg), 50, 1000, 8, 4, 4, 1, 1, None, None)
        rows = [
            row,
            row._replace(original_bytes=2000, extra_bytes=10, mae=2),
            row._replace(original_bytes=3000, extra_bytes=12, mae=6),
        ]
        pooled = list(seed_means(rows + [r._replace(seed=82) for r in rows]))
        self.assertEqual([r.seed for r in pooled], [81, 82])
        self.assertEqual(pooled[0].cost, 0.5)
        self.assertEqual(pooled[0].mae, 3)
        self.assertEqual(pooled[0].events, 12)
