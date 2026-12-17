import copy
import random
import unittest

import yaml

from analysis.budgets import sampler_config
from analysis.floor import FAMILIES, SEEDS, options, selections, tune_scores
from analysis.floor_results import segments, with_ablation
from analysis.frontier import Point
from analysis.reconstruction import Dequeue, measure_events
from analysis.replay import Policy, Sampler, Trace, online_policy, replay
from control.generate_p4_params import ROOT, parameters
from experiments.shapes import CALIBRATION
from experiments.shapes import SEEDS as SHAPE_SEEDS
from experiments.transfer import RATES


class FloorTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        self.policy = Policy("floor", (8, 16, 8, 2, 8))

    def test_flag_requires_low_fall_and_boolean(self):
        self.assertNotIn("CHANGE_WATCH_AT_RELEASE", parameters(self.cfg))
        cfg = copy.deepcopy(self.cfg)
        cfg["change"]["watch_at_release"] = True
        with self.assertRaises(ValueError):
            parameters(cfg)
        cfg = sampler_config(self.cfg, 2000, self.policy)
        self.assertEqual(parameters(cfg)["CHANGE_WATCH_AT_RELEASE"], 1)
        self.assertEqual(online_policy(cfg), self.policy)
        cfg["change"]["watch_at_release"] = False
        self.assertNotIn("CHANGE_WATCH_AT_RELEASE", parameters(cfg))
        self.assertEqual(online_policy(cfg).name, "gated")
        cfg["change"]["watch_at_release"] = 1
        with self.assertRaises(ValueError):
            parameters(cfg)

    def test_equal_grids_and_independent_confirmation(self):
        self.assertTrue(set(SEEDS).isdisjoint(SHAPE_SEEDS + CALIBRATION))
        groups = {name: set() for name in FAMILIES}
        for p in options(self.cfg):
            groups[p.name].add(p.args)
        self.assertEqual(groups["gated"], groups["floor"])
        self.assertEqual(groups["ratelevel"], groups["ratefloor"])

    def test_floor_is_per_packet_and_does_not_promote_quiet(self):
        policies = [self.policy, Policy("ratefloor", (64, 84, 8, 2, 8, "margin", "depth"))]
        for p in policies:
            cfg = sampler_config(self.cfg, 1000, p)
            sampler = Sampler(p, cfg, port=(2, 2))
            depths = (61, 63, 64, 65, 66, 64, 63, 56)
            emitted = [sampler.step(Dequeue(2, 2, i, i, q, None)) for i, q in enumerate(depths, 1)]
            self.assertEqual(emitted, [True, False, True, False, True, True, False, True])
            self.assertEqual(sampler.port.state, 0)
            self.assertEqual(sampler.port.recovery_count, 0)

    def test_cached_scores_agree_with_full_replay(self):
        def points(switch, depths):
            return [Dequeue(switch, 2, i, 2000 * i, q, None) for i, q in enumerate(depths, 1)]

        up = points(1, [0, 4, 0, 1, 7, 0, 0, 0, 0, 0, 0, 0])
        down = points(2, [0, 48, 62, 64, 66, 64, 65, 83, 86, 90, 93, 96])
        trace = Trace(up, down, 576 * len(up), 0)
        policies = [self.policy, Policy("gated", self.policy.args)]
        for family in ("ratelevel", "ratefloor"):
            for watch in (4, 32, 64):
                policies.append(Policy(family, (watch, 88, 8, 2, 8, "margin", "depth")))
        for rate in RATES:
            scores = tune_scores(trace, self.cfg, rate, policies)
            for p, (label, mae, cost) in zip(policies, scores, strict=True):
                run = replay(trace, p, sampler_config(self.cfg, rate, p))
                ((_, _, metrics),) = measure_events(
                    run.points, self.cfg["queue"], (50,), include_same_us=True
                )
                self.assertEqual(label, p.label)
                self.assertEqual(mae, metrics.mae_packets)
                self.assertEqual(cost, 100 * sum(run.extra_bytes) / trace.original_bytes)

    def test_release_depth_error_bound_on_both_triggers(self):
        rng = random.Random(44)
        samples = [(rng.randrange(129), i * 712) for i in range(1200)]
        for p in (self.policy, Policy("ratefloor", (64, 84, 8, 2, 8, "margin", "depth"))):
            cfg = sampler_config(self.cfg, 500, p)
            sampler = Sampler(p, cfg, port=(2, 2))
            for i, (q, ts) in enumerate(samples, 1):
                sampler.step(Dequeue(2, 2, i, ts, q, None))
                if q >= 64:
                    self.assertLessEqual(abs(q + 1 - sampler.port.report_code), 1)

    def test_cap_allows_unused_budget_and_common_matches(self):
        curves = {
            name: [Point(0.7, 1.0, "low"), Point(0.85 if name == "floor" else 1.1, 0.2, "high")]
            for name in FAMILIES
        }
        for plan, name, target, pair in selections(curves):
            expected = 0.85 if plan == "common" else min(float(plan[4:]), curves[name][-1].cost)
            self.assertEqual(target, expected)
            self.assertAlmostEqual(sum(p.cost * w for p, w in pair), target)
            self.assertAlmostEqual(sum(w for _, w in pair), 1)

    def test_toggle_only_changes_the_rule(self):
        plans = {
            ("cap-1.0", "floor"): {self.policy: 1},
            ("cap-1.0", "ratefloor"): {
                Policy("ratefloor", (48, 72, 8, 2, 8, "depth", "margin")): 0.2,
                Policy("ratefloor", (64, 80, 8, 2, 8, "depth", "margin")): 0.8,
            },
        }
        selected = with_ablation(plans)
        for before, after in (("gated", "floor"), ("ratelevel", "ratefloor")):
            self.assertEqual(
                {p.args: w for p, w in selected["toggle", before].items()},
                {p.args: w for p, w in plans["cap-1.0", after].items()},
            )

    def test_segment_and_depth_contributions_use_full_denominator(self):
        data = [
            {
                "window_ms": ms,
                "covered_points": ms,
                "absolute_error_sum": value,
                "high_depth_error_sum": 13,
                "high_depth_points": 39,
            }
            for ms, value in [(10, 2), (50, 20), (25, 8)]
        ]
        split = segments(data)
        self.assertEqual(split["first25"], 12 / 50)
        self.assertEqual(split["next15"], 6 / 50)
        self.assertEqual(split["last10"], 2 / 50)
        self.assertEqual(split["high"], 13 / 50)
        self.assertEqual(split["low"], 7 / 50)
