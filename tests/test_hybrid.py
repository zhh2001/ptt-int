import unittest
from pathlib import Path

import yaml

from analysis.budgets import sampler_config
from analysis.floor import tune_scores
from analysis.hybrid import BATCHES, FANIN, HOLDS, SEEDS, grid
from analysis.model import port_config
from analysis.reconstruction import Dequeue, measure_events
from analysis.replay import Policy, Trace, online_policy, replay
from control.generate_p4_params import parameters
from experiments.batches import SEEDS as PREVIOUS
from experiments.transfer import RATES


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load(Path("config/change.yaml").read_text())

    def test_grid_and_independent_test_seeds(self):
        choices = set(grid(self.cfg))
        self.assertEqual(len(choices), 4 * 24 * 4 * 3)
        self.assertEqual({p.args[0] for p in choices}, {1, 2, 4, 8})
        self.assertEqual(len(set(SEEDS)), 8)
        self.assertTrue(set(SEEDS).isdisjoint(PREVIOUS + HOLDS + FANIN + BATCHES))

    def test_port_depths_and_online_roundtrip(self):
        for rule, thresholds in (
            ("depth", (56, 56, 56)),
            ("delay", (28, 56, 96)),
            ("margin", (76, 56, 16)),
        ):
            p = Policy("hybrid", (1, 56, 6, 2, 8, rule))
            for rate, depth in zip(RATES, thresholds, strict=True):
                cfg = sampler_config(self.cfg, rate, p)
                self.assertEqual(online_policy(cfg), p)
                macros = parameters(cfg)
                self.assertEqual(macros["WATCH_DEPTH"], 56)
                self.assertEqual(macros["PORT_WATCH_DEPTH"], depth)
                for port in ((1, 2), (2, 1), (2, 2)):
                    local = port_config(cfg, *port)
                    self.assertEqual(
                        local["watch_depth"]["packets"], depth if port == (2, 2) else 56
                    )
        self.assertNotIn("WATCH_DEPTH", parameters(self.cfg))

    def test_depth_validation(self):
        cfg = sampler_config(self.cfg, 2000, Policy("hybrid", (2, 20, 4, 2, 8, "depth")))
        for value, rule in (
            (0, "depth"),
            (97, "depth"),
            (True, "depth"),
            (3.5, "delay"),
            (12, "unknown"),
        ):
            with self.assertRaises(ValueError):
                parameters(dict(cfg, watch_depth={"packets": value, "rule": rule}))

    def test_cached_grid_matches_replay_with_both_ports(self):
        def points(switch, depths):
            return [Dequeue(switch, 2, i, 2500 * i, q, None) for i, q in enumerate(depths, 1)]

        up = points(1, [0, 3, 4, 8, 1, 2, 0, 5, 7, 1, 0, 4, 6, 2, 1])
        down = points(2, [0, 6, 11, 25, 32, 40, 45, 52, 70, 71, 72, 80, 83, 92, 96])
        trace = Trace(up, down, 576 * len(up), 0)
        policies = [p for p in grid(self.cfg) if p.args[1] in (4, 28, 56, 96)]
        for rate in RATES:
            scores = tune_scores(trace, self.cfg, rate, policies)
            for policy, (label, mae, cost) in zip(policies, scores, strict=True):
                cfg = sampler_config(self.cfg, rate, policy)
                run = replay(trace, policy, cfg)
                ((_, _, metrics),) = measure_events(
                    run.points, cfg["queue"], (50,), include_same_us=True
                )
                self.assertEqual(label, policy.label)
                self.assertEqual(mae, metrics.mae_packets)
                self.assertEqual(cost, 100 * sum(run.extra_bytes) / trace.original_bytes)
