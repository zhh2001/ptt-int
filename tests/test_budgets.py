import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from analysis.budgets import (
    candidates,
    choose,
    combine_rates,
    parameter_cost,
    sampler_config,
    score_run,
    tuning_scores,
)
from analysis.compare import Result, write_csv
from analysis.model import port_config
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Trace, online_policy
from control.generate_p4_params import ROOT, parameters
from experiments.budgets import TEST_SEEDS, TUNE_SEEDS
from experiments.confirm import WINDOWS
from experiments.horizons import SEEDS as HORIZON_SEEDS
from experiments.transfer import MIXES, RATES, schedule


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        self.a = Policy("gated", (4, 16, 6, 2, 8))
        self.b = Policy("gated", (2, 8, 4, 2, 8))
        self.static = Policy("levelgated", (28, 88, 3, 2, 8))

    def test_seed_splits_cover_each_cell(self):
        self.assertTrue(set(TUNE_SEEDS).isdisjoint(TEST_SEEDS))
        self.assertTrue(set(HORIZON_SEEDS).isdisjoint(TUNE_SEEDS + TEST_SEEDS))
        for seeds in (TUNE_SEEDS, TEST_SEEDS):
            cells = [(c["seed"], c["rate"], c["mix"]) for c in schedule(seeds)]
            self.assertCountEqual(cells, itertools.product(seeds, RATES, MIXES))

    def test_base_horizons_and_local_far_floor(self):
        for p in candidates(self.cfg):
            for rate in RATES:
                cfg = sampler_config(self.cfg, rate, p)
                params = parameters(cfg)
                self.assertEqual(params["PORT_EPOCH_US"] * rate, 5000000)
                if p.name == "gated":
                    self.assertEqual(online_policy(cfg), p)
                    near, far = p.args[:2]
                    local = port_config(cfg, 2, 2)["predictor"]
                    self.assertEqual(local["near_horizon"], near)
                    self.assertEqual(local["far_horizon"], far * (2 if rate == 2000 else 1))
                    self.assertEqual(port_config(cfg, 1, 2)["predictor"]["far_horizon"], far)
        self.assertNotIn("port_epoch", self.cfg)

    def test_replay_uses_each_candidates_local_span_and_checks_online_bytes(self):
        points = [(0, 0), (2500, 12), (2501, 14), (5000, 96)]
        up = [Dequeue(1, 2, i, t, 0, 0 if i == 1 else None) for i, (t, _) in enumerate(points, 1)]
        down = [Dequeue(2, 2, i, t, q, q) for i, (t, q) in enumerate(points, 1)]
        trace = Trace(up, down, 2000, 112)
        deployed = sampler_config(self.cfg, 2000, self.a)
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "trains.csv").write_text("kind,first_seq,count\nbackground,1,4\n")

            def score():
                return list(
                    score_run(
                        folder, self.cfg, 2000, 131, [self.a, self.b], (50,), deployed=deployed
                    )
                )

            with patch("analysis.compare.load_trace", return_value=trace) as load:
                a, b = score()
                load.assert_called_once_with(folder)
                self.assertEqual((a.extra_bytes, b.extra_bytes), (112, 92))
                self.assertEqual(a.mae, 0)
                self.assertAlmostEqual(b.mae, 2 / 3)
                load.return_value = trace._replace(measured_bytes=92)
                with self.assertRaisesRegex(ValueError, "link cost"):
                    score()

    def test_shared_selection_enforces_the_cap_at_every_rate(self):
        scores = {}
        for rate in RATES:
            scores[rate, self.a.label] = (0.1, 1.01 if rate == 500 else 0.7)
            scores[rate, self.b.label] = (0.2, 0.9)
            scores[rate, self.static.label] = (0.3, 1.0)
        policies = [self.a, self.b, self.static]
        shared = choose(scores, policies, RATES)
        self.assertEqual(shared[1.0, "gated"], self.b)
        self.assertEqual(shared[1.0, "levelgated"], self.static)
        self.assertEqual(shared[1.1, "gated"], self.a)
        self.assertNotIn((0.8, "gated"), shared)
        self.assertEqual(choose(scores, policies, (2000,))[1.0, "gated"], self.a)

    def test_tuning_pools_bytes_but_not_event_counts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rate in RATES:
                for i, mix in enumerate(MIXES):
                    folder = root / str(rate) / mix
                    folder.mkdir(parents=True)
                    for seed in (1, 2):
                        write_csv(
                            folder / f"tuning-{seed}.csv",
                            [
                                {
                                    "policy": self.a.label,
                                    "mae": i,
                                    "extra_bytes": 2,
                                    "original_bytes": 100 * (i + 1) * seed,
                                    "events": i + 1,
                                }
                            ],
                        )
            scores = tuning_scores(root, (1, 2))
            self.assertEqual(scores[500, self.a.label], (1, 0.75))

    def test_cross_rate_estimates_keep_seeds_and_rate_specific_policies_paired(self):
        by_rate = {}
        for rate in RATES:
            plan = {(1.0, "gated"): self.a, (1.0, "levelgated"): self.static}
            local = dict(plan)
            if rate == 2000:
                local[1.0, "gated"] = self.b
            rows = [
                Result(seed, policy, window, 1000, 10, 6, 6, 1, mae + seed, None, None)
                for seed in (1, 2)
                for window in WINDOWS
                for policy, mae in ((self.a, 0.3), (self.b, 0.6), (self.static, 0.5))
            ]
            by_rate[rate] = rows, {"shared": plan, "per_rate": local}
        summary, penalties = combine_rates(by_rate)
        costs = {r["family"]: r for r in penalties}
        self.assertAlmostEqual(costs["gated"]["mae_shared_minus_per_rate"], -0.1)
        self.assertEqual(costs["levelgated"]["mae_shared_minus_per_rate"], 0)
        scores = {
            r["strategy"]: r
            for r in summary
            if r["window_ms"] == 50 and r["policy"].startswith("levelgated-")
        }
        for strategy, difference in (("shared", 0.2), ("per_rate", 0.1)):
            self.assertEqual(scores[strategy]["pairs"], 2)
            self.assertEqual(scores[strategy]["events"], 36)
            self.assertAlmostEqual(scores[strategy]["diff_vs_ptt"], difference)

    def test_shared_minus_local_pairs_same_seed(self):
        def row(p, seed, mae, extra):
            return Result(seed, p, 50, 1000, extra, 1, 1, 1, mae, None, None)

        rows = [
            row(self.a, 1, 0.6, 9),
            row(self.a, 2, 0.4, 8),
            row(self.b, 2, 0.3, 10),
            row(self.b, 1, 0.5, 9),
        ]
        plans = {"shared": {(1.0, "gated"): self.a}, "per_rate": {(1.0, "gated"): self.b}}
        (effect,) = parameter_cost(rows, plans, 500)
        self.assertAlmostEqual(effect["mae_shared_minus_per_rate"], 0.1)
        self.assertAlmostEqual(effect["overhead_pp_shared_minus_per_rate"], -0.1)
