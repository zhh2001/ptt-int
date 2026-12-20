import unittest
from pathlib import Path

import yaml

from analysis.budgets import candidates, sampler_config
from analysis.fast_watch import fast_grid, score
from analysis.floor import tune_scores
from analysis.model import Port
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Replay, Sampler, Trace, online_policy, replay
from control.generate_p4_params import parameters


class FastWatchTests(unittest.TestCase):
    def setUp(self):
        self.base = yaml.safe_load(Path("config/change.yaml").read_text())
        self.policy = Policy("fast", (1, 16, 8, 2, 8))
        self.cfg = sampler_config(self.base, 1000, self.policy)

    def test_grid_and_flag(self):
        args = {p.args for p in candidates(self.base) if p.name == "gated"}
        self.assertEqual(len(args), 40)
        self.assertEqual({p.args for p in fast_grid(self.base)}, args)
        self.assertEqual(online_policy(self.cfg), self.policy)
        self.assertEqual(parameters(self.cfg)["FAST_WATCH"], 1)
        self.assertNotIn("FAST_WATCH", parameters(self.base))
        self.cfg["change"]["fast_watch"] = False
        self.assertNotIn("FAST_WATCH", parameters(self.cfg))
        self.cfg["change"]["fast_watch"] = 1
        with self.assertRaises(ValueError):
            parameters(self.cfg)
        self.cfg["change"]["fast_watch"] = True
        self.cfg["watch_depth"] = {"packets": 32, "rule": "depth"}
        with self.assertRaises(ValueError):
            parameters(self.cfg)

    def test_quiet_entry_preserves_wire_projection_and_recovery(self):
        fast = Port()
        original = Port()
        cfg = sampler_config(self.base, 1000, Policy("gated", self.policy.args))
        for q, ts in [(0, 0), (6, 4999), (6, 5000)]:
            a = fast.step(q, ts, self.cfg)
            b = original.step(q, ts, cfg)
            if ts < 5000:
                self.assertEqual(fast.state, 0)
        self.assertTrue(a[0])
        self.assertFalse(b[0])
        self.assertEqual(a[2], 30)
        self.assertEqual(a[2], b[2])
        self.assertEqual((fast.state, original.state), (1, 0))
        for i, q in enumerate([12, 12, 12], 2):
            fast.step(q, i * 5000, self.cfg)
        self.assertEqual(fast.state, 0)
        fast.step(90, 25000, self.cfg)
        self.assertEqual(fast.state, 2)

    def test_reset_and_replay_isolation(self):
        enabled = Sampler(self.policy, self.base, port=(2, 2))
        control = Sampler(Policy("gated", self.policy.args), self.cfg, port=(2, 2))
        for i, (q, ts) in enumerate([(0, 0), (30, 21000), (36, 26000)], 1):
            p = Dequeue(2, 2, i, ts, q, None)
            enabled.step(p)
            control.step(p)
            if i == 2:
                self.assertEqual(enabled.port.state, 0)
        self.assertEqual((enabled.port.state, control.port.state), (1, 0))

    def test_fast_projection_boundary(self):
        for initial, expected in ((11, 1), (12, 0), (24, 0)):
            port = Port()
            port.step(initial, 0, self.cfg)
            port.step(16, 5000, self.cfg)
            self.assertEqual(port.state, expected)

    def test_tuning_matches_reconstruction_at_every_rate(self):
        depths = [0, 1, 7, 9, 10, 14, 21, 23, 34, 52, 62, 70, 75, 83, 91, 96]
        trace = Trace(
            [Dequeue(1, 2, i, i * 2000, i % 7, None) for i in range(1, 17)],
            [Dequeue(2, 2, i, i * 2500, q, None) for i, q in enumerate(depths, 1)],
            576 * len(depths),
            0,
        )
        trains = [{"first_seq": 1, "kind": "a", "count": len(depths)}]
        policies = list(fast_grid(self.base))
        for rate in (500, 1000, 2000):
            scores = tune_scores(trace, self.base, rate, policies)
            for policy, (_, mae, cost) in zip(policies, scores, strict=True):
                cfg = sampler_config(self.base, rate, policy)
                run = replay(trace, policy, cfg)
                metrics, _ = score(run, trains, cfg["queue"], trace.original_bytes)
                self.assertAlmostEqual(metrics["a"]["cost"], cost)
                self.assertAlmostEqual(metrics["a"]["mae50"], mae)

    def test_early_underestimation_excludes_last_ten_and_keeps_prior_record(self):
        points = [
            Dequeue(2, 2, i, ts, q, sample)
            for i, (ts, q, sample) in enumerate(
                [
                    (0, 3, 3),
                    (10000, 5, None),
                    (20000, 0, None),
                    (49999, 8, 8),
                    (50000, 10, None),
                    (60000, 11, None),
                    (60000, 96, 96),
                ],
                1,
            )
        ]
        run = Replay(points, [20, 0, 0, 20, 0, 0, 20], [0, 0, 0, 1, 1, 1, 2])
        trains = [
            {"first_seq": 1, "count": 2, "kind": "a"},
            {"first_seq": 3, "count": 5, "kind": "a"},
        ]
        metrics, events = score(run, trains, self.cfg["queue"], 1000)
        a = metrics["a"]
        self.assertEqual(events, {"a": 1})
        self.assertEqual(a["early_under"], 2 / 5)
        self.assertEqual(a["quiet_under"], 2 / 5)
        self.assertEqual(a["early_watch"], 1)
        self.assertEqual(a["mae10"], 2.5)
        self.assertEqual(a["mae50"], 2)
        self.assertEqual(a["miss"], 2)
        self.assertEqual(a["cost"], 6)
