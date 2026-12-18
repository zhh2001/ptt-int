import unittest
from pathlib import Path

import yaml

from analysis.baselines import WORKLOADS, aggregate, grid, selections
from analysis.floor import tune_scores
from analysis.frontier import Point
from analysis.reconstruction import Dequeue, measure_events
from analysis.replay import Policy, Sampler, Trace, replay


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load(Path("config/change.yaml").read_text())

    def test_reactive_keeps_periodic_phase_and_forces_high_reports(self):
        sampler = Sampler(Policy("reactive", (3,)), self.cfg)
        points = [
            Dequeue(2, 2, i, i, q, None)
            for i, q in enumerate([1, 95, 96, 80, 99, 2, 3])
        ]
        self.assertEqual(
            [sampler.step(p) for p in points],
            [True, False, True, True, True, False, True],
        )

    def test_baseline_tuning_matches_replay(self):
        depths = [0, 10, 15, 16, 30, 50, 64, 84, 85, 94, 96, 98, 30, 20]
        up = [
            Dequeue(1, 2, i, i * 1000, i % 4, None) for i in range(1, len(depths) + 1)
        ]
        down = [Dequeue(2, 2, i, i * 1200, q, None) for i, q in enumerate(depths, 1)]
        trace = Trace(up, down, 576 * len(up), 0)
        policies = [
            p for p in grid(self.cfg) if p.name in ("periodic", "reactive", "delta")
        ]
        self.assertEqual(len(set(policies)), 94)
        scores = tune_scores(trace, self.cfg, 1000, policies)
        for policy, (label, mae, cost) in zip(policies, scores, strict=True):
            run = replay(trace, policy, self.cfg)
            ((_, _, metrics),) = measure_events(
                run.points, self.cfg["queue"], (50,), include_same_us=True
            )
            self.assertEqual(label, policy.label)
            self.assertEqual(mae, metrics.mae_packets)
            self.assertEqual(cost, 100 * sum(run.extra_bytes) / trace.original_bytes)

    def test_single_can_use_a_point_off_the_mixture_frontier(self):
        a, b, c = Point(0.8, 3, "a"), Point(1, 2.5, "b"), Point(1.2, 1, "c")
        selected = dict(selections([a, b, c], 1))
        self.assertEqual(selected["single"], [(b, 1.0)])
        self.assertEqual(selected["mixture"], [(a, 0.5), (c, 0.5)])
        with self.assertRaises(ValueError):
            dict(selections([a, b, c], 0.7))

    def test_workloads_have_equal_weight_and_bootstrap_pairs_within_seed(self):
        scores = {}
        for offset, (name, (tuning, seeds, kinds)) in enumerate(WORKLOADS.items()):
            self.assertTrue(set(tuning).isdisjoint(seeds))
            scores[name] = [
                {
                    "plan": "mixture-1.00",
                    "service_pps": "all",
                    "family": family,
                    "kind": kind,
                    "seed": seed,
                    "mae50": seed + (offset if family == "ratelevel" else 0),
                    "mae25": seed,
                    "mae10": seed - int(family == "ratelevel"),
                    "cost": seed,
                }
                for seed in seeds
                for kind in kinds
                for family in ("gated", "ratelevel")
            ]
        means, gaps = aggregate(scores)
        self.assertAlmostEqual(means[1]["mae50"] - means[0]["mae50"], 1)
        self.assertEqual(len(gaps), 10)
        for row in gaps:
            expected = {"mae50": 1, "mae10": -1}.get(row["metric"], 0)
            for key in ("difference", "lo95", "hi95"):
                self.assertEqual(row[key], expected)
