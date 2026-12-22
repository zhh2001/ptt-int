import unittest
from collections import Counter

import yaml

from analysis.budgets import sampler_config
from analysis.floor import window_scores
from analysis.frontier import Point
from analysis.immediate import variants
from analysis.joint import choices
from analysis.reconstruction import CLOCK_MASK, Dequeue, measure_events
from analysis.replay import Policy, Sampler, Trace, replay
from control.generate_p4_params import ROOT


class ImmediateTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        self.depth = (64, 80, 6, 2, 8, "depth", "depth")

    def sampler(self, family, rate=1000):
        args = (1, 2, 6, 2, 8) if family in ("gated", "prompt") else self.depth
        policy = Policy(family, args)
        return Sampler(policy, sampler_config(self.cfg, rate, policy), port=(2, 2))

    @staticmethod
    def step(sampler, t, q):
        sent = sampler.step(Dequeue(2, 2, 1, t, q, None))
        return sampler.port.state, sent

    def test_grid_reuses_both_original_trigger_sets(self):
        counts = Counter(p.name for p in variants(self.cfg))
        self.assertEqual(counts, {"instant": 6408, "epoch": 6408, "prompt": 40})

    def test_per_packet_state_is_applied_to_the_same_departure(self):
        s = self.sampler("instant")
        self.assertEqual(self.step(s, 0, 62), (0, True))
        self.assertEqual(self.step(s, 1, 64), (1, True))
        self.assertEqual(self.step(s, 2, 79), (1, True))
        self.assertEqual(self.step(s, 3, 80), (2, True))
        self.assertEqual(self.step(s, 4, 79), (1, False))
        self.assertEqual(self.step(s, 5, 78), (1, True))
        self.assertEqual(self.step(s, 6, 66), (1, True))
        self.assertEqual(self.step(s, 7, 60), (0, False))
        self.assertEqual(self.step(s, 8, 58), (0, True))

    def test_per_packet_refresh_survives_timestamp_wrap(self):
        s = self.sampler("instant")
        self.assertEqual(self.step(s, CLOCK_MASK, 80), (2, True))
        self.assertEqual(self.step(s, 99998, 80), (2, False))
        self.assertEqual(self.step(s, 99999, 80), (2, True))

    def test_immediate_recovery_preserves_epoch_clock_and_resets(self):
        s = self.sampler("epoch", rate=2000)
        self.assertEqual(self.step(s, 10000, 64), (0, True))
        self.assertEqual(self.step(s, 12499, 66), (0, False))
        self.assertEqual(self.step(s, 12500, 80), (2, True))
        self.assertEqual(self.step(s, 22501, 63)[0], 2)
        self.assertEqual(self.step(s, 25001, 63)[0], 0)
        self.assertEqual(self.step(s, 35001, 80)[0], 2)
        self.assertEqual(self.step(s, 135001, 63)[0], 0)

    def test_both_epoch_triggers_can_drop_two_states_on_one_update(self):
        for family in ("gated", "ratelevel", "prompt", "epoch"):
            s = self.sampler(family)
            self.step(s, 0, 0)
            self.assertEqual(self.step(s, 5000, 96)[0], 2)
            self.assertEqual(self.step(s, 9000, 0)[0], 2)
            expected = 0 if family in ("prompt", "epoch") else 2
            self.assertEqual(self.step(s, 10000, 0)[0], expected)
            self.assertEqual(s.port.recovery_count, int(expected == 2))

    def test_cached_two_port_scores_agree_with_individual_replay(self):
        depths = [0, 20, 65, 68, 79, 80, 69, 60, 64, 91, 94, 96]
        up, down = [
            [
                Dequeue(hop, 2, i + 1, i * 1100, d if hop == 2 else d // 2, None)
                for i, d in enumerate(depths)
            ]
            for hop in (1, 2)
        ]
        trace = Trace(up, down, 576 * len(up), 0)
        policies = [Policy("prompt", (2, 4, 6, 2, 8))] + [
            Policy(name, (64, 80, 6, 2, 8, "margin", "depth")) for name in ("epoch", "instant")
        ]
        for rate in (500, 1000, 2000):
            cached = window_scores(trace, self.cfg, rate, policies, (10, 50))
            for p, (name, values, cost) in zip(policies, cached, strict=True):
                run = replay(trace, p, sampler_config(self.cfg, rate, p))
                self.assertEqual(name, p.label)
                self.assertAlmostEqual(cost, 100 * sum(run.extra_bytes) / trace.original_bytes)
                for _, ms, event in measure_events(
                    run.points, self.cfg["queue"], (10, 50), include_same_us=True
                ):
                    self.assertEqual(values[ms], event.mae_packets)

    def test_match_only_extends_the_flat_zero_error_part(self):
        pts = [
            Point(0.5, 0, "a"),
            Point(0.75, 0, "c"),
            Point(0.75, 0, "b"),
            Point(1.0, 0.1, "d"),
            Point(1.25, 0, "e"),
        ]
        pairs = {mode: pair for mode, _, pair in choices({50: pts, 10: pts}, 1, 100)}
        self.assertEqual(pairs["matched"], [(pts[2], 0.5), (pts[4], 0.5)])
        self.assertEqual(pairs["single"], [(pts[0], 1.0)])
        self.assertEqual(pairs["cap"], pairs["single"])
        for bad in ([Point(0.8, 0.1, "a")], [Point(0.8, 0, "a")]):
            with self.assertRaises(ValueError):
                list(choices({50: bad, 10: bad}, 1, 100))


if __name__ == "__main__":
    unittest.main()
