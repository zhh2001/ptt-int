import itertools
import unittest

import yaml

from analysis.compare import Result
from analysis.epochs import epoch_effects, window_parts
from analysis.model import port_config
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Trace, replay
from control.generate_p4_params import ROOT, parameters
from experiments.epochs import CONFIRM_SEEDS, confirmation_schedule, normalized_config
from experiments.transfer import RATES, TEST_SEEDS


class EpochTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())

    def test_schedule_contains_independent_balanced_seeds(self):
        self.assertTrue(set(CONFIRM_SEEDS).isdisjoint(TEST_SEEDS))
        cells = [(r["seed"], r["rate"], r["mix"]) for r in confirmation_schedule()]
        self.assertCountEqual(cells, itertools.product(CONFIRM_SEEDS, RATES, ("balanced",)))

    def test_only_bottleneck_update_and_gap_scale(self):
        base = parameters(self.cfg)
        for rate, interval in zip(RATES, (10000, 5000, 2500), strict=True):
            cfg = normalized_config(self.cfg, rate)
            params = parameters(cfg)
            self.assertEqual({k: params[k] for k in base}, base)
            self.assertEqual(params["PORT_EPOCH_US"], interval)
            self.assertEqual(params["PORT_GAP_RESET_US"], 4 * interval)
            self.assertEqual(port_config(cfg, 2, 2)["predictor"]["epoch_us"], interval)
            for pair in ((1, 2), (2, 1)):
                self.assertEqual(port_config(cfg, *pair)["predictor"]["epoch_us"], 5000)
        self.assertNotIn("port_epoch", self.cfg)

    def test_port_horizons_require_a_valid_pair(self):
        for pair in (
            {"near_horizon": 4},
            {"far_horizon": 32},
            {"near_horizon": 8, "far_horizon": 8},
            {"near_horizon": 4, "far_horizon": 24},
            {"near_horizon": 4, "far_horizon": 512},
        ):
            cfg = normalized_config(self.cfg, 2000)
            cfg["port_epoch"].update(pair)
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                parameters(cfg)

    def test_port_projection_overrides_only_the_local_prediction(self):
        cfg = normalized_config(self.cfg, 1000)
        cfg["port_epoch"].update(near_horizon=8, far_horizon=32)
        params = parameters(cfg)
        self.assertEqual((params["PORT_NEAR_SHIFT"], params["PORT_FAR_SHIFT"]), (5, 3))
        self.assertEqual((params["NEAR_SHIFT"], params["FAR_SHIFT"]), (6, 4))

        def points(switch):
            return [
                Dequeue(switch, 2, i, 5000 * (i - 1), q, None)
                for i, q in enumerate((0, 12, 14, 42), 1)
            ]

        trace = Trace(points(1), points(2), 1000, 0)
        pred = Policy("gated", (4, 16, 6, 2, 8))
        static = Policy("levelgated", (28, 88, 3, 2, 8))
        run = replay(trace, pred, cfg)
        self.assertEqual(run.states, [0, 1, 1, 2])
        self.assertEqual(run.extra_bytes[2], 20)
        self.assertEqual(replay(trace, static, cfg), replay(trace, static, self.cfg))

    def test_invalid_port_or_gap(self):
        for key, value in (
            ("switch_id", 4096),
            ("egress_port", 511),
            ("epoch_us", 0),
            ("epoch_us", 25000),
        ):
            cfg = normalized_config(self.cfg, 500)
            cfg["port_epoch"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                parameters(cfg)

    def test_both_triggers_use_the_same_port_epoch(self):
        def points(switch):
            return [Dequeue(switch, 2, 1, 0, 0, None), Dequeue(switch, 2, 2, 2500, 96, None)]

        trace = Trace(points(1), points(2), 1000, 0)
        for policy in (Policy("gated", (4, 16, 6, 2, 8)), Policy("levelgated", (28, 88, 3, 2, 8))):
            self.assertEqual(replay(trace, policy, self.cfg).states, [0, 0])
            self.assertEqual(
                replay(trace, policy, normalized_config(self.cfg, 2000)).states, [0, 2]
            )

    def test_window_parts_keep_the_full_event_denominator(self):
        event = {
            "dataset": "transfer",
            "mix": "growth",
            "mode": "fixed",
            "seed": 91,
            "policy": "gated",
            "kind": "background",
            "seq": 100,
        }
        rows = [
            dict(
                event,
                window_ms=50,
                covered_points=9,
                absolute_error_sum=18,
                samples=6,
                watch_samples=3,
                burst_samples=2,
            ),
            dict(
                event,
                window_ms=25,
                covered_points=5,
                absolute_error_sum=3,
                samples=4,
                watch_samples=2,
                burst_samples=2,
            ),
        ]
        (part,) = window_parts(rows)
        self.assertEqual(part["early_points"], 4)
        self.assertEqual(part["early_samples"], 2)
        self.assertEqual(part["early_watch_samples"], 1)
        self.assertEqual(part["early_burst_samples"], 0)
        self.assertEqual(part["late_burst_samples"], 2)
        self.assertAlmostEqual(part["early_contribution"], 15 / 9)
        self.assertAlmostEqual(part["late_contribution"], 3 / 9)
        self.assertEqual(part["early_contribution"] + part["late_contribution"], 2)

    def test_epoch_effects_pair_seeds_before_subtraction(self):
        policy = Policy("gated", (4, 16, 6, 2, 8))

        def row(seed, error, extra):
            return Result(seed, policy, 50, 1000, extra, 1, 1, 1, error, None, None)

        (effect,) = epoch_effects(
            {
                "fixed": [row(1, 1.5, 12), row(2, 2.5, 11)],
                "normalized": [row(2, 2, 10), row(1, 1, 9)],
            }
        )
        self.assertEqual(effect["pairs"], 2)
        for key in ("mae_fixed_minus_normalized", "lo95", "hi95"):
            self.assertEqual(effect[key], 0.5)
        self.assertAlmostEqual(effect["cost_pp_fixed_minus_normalized"], 0.2)
