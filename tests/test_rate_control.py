import itertools
import tempfile
import unittest
from pathlib import Path

import yaml

from analysis.budgets import TEST_SEEDS, TUNE_SEEDS, candidates, score_run
from analysis.compare import write_csv
from analysis.rate_control import CONFIRM_SEEDS, constrained, grid, score_trace
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Sampler, level_policy, rate_threshold
from control.generate_p4_params import ROOT
from experiments.epochs import normalized_config
from experiments.transfer import MIXES, RATES, schedule


class RateControlTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())

    def test_confirmation_pairs_all_cells_on_fresh_seeds(self):
        self.assertTrue(set(CONFIRM_SEEDS).isdisjoint(TEST_SEEDS + TUNE_SEEDS))
        cells = [(r["seed"], r["rate"], r["mix"]) for r in schedule(CONFIRM_SEEDS)]
        self.assertCountEqual(cells, itertools.product(CONFIRM_SEEDS, RATES, MIXES))

    def test_scaling_respects_reference_and_clips_at_both_ends(self):
        for rule, expected in (
            ("depth", [64, 64, 64]),
            ("delay", [32, 64, 96]),
            ("margin", [80, 64, 32]),
        ):
            self.assertEqual(
                [rate_threshold(64, rule, 96, 5000, u) for u in (10000, 5000, 2500)], expected
            )
        self.assertEqual(rate_threshold(20, "margin", 96, 5000, 2500), 1)
        self.assertEqual(rate_threshold(96, "margin", 96, 5000, 10000), 96)
        with self.assertRaises(ValueError):
            rate_threshold(28, "unknown", 96, 5000, 2500)

    def test_independent_rules_only_change_the_target_port(self):
        policy = Policy("ratelevel", (64, 84, 4, 2, 8, "margin", "depth"))
        cfg = normalized_config(self.cfg, 2000)
        for port in ((1, 2), (2, 1)):
            self.assertEqual(level_policy(policy, cfg, port).args[:2], (64, 84))
        sampler = Sampler(policy, cfg, port=(2, 2))
        self.assertEqual(sampler.fixed, (32, 84))
        for i, (q, expected) in enumerate(((0, 0), (31, 0), (32, 1), (83, 1), (84, 2)), 1):
            sampler.step(Dequeue(2, 2, i, 2500 * i, q, None))
            self.assertEqual(sampler.port.state, expected)

    def test_grid_nests_the_static_control_and_excludes_inversions(self):
        settings = list(grid(self.cfg))
        expected = [p.args for p in candidates(self.cfg) if p.name == "levelgated"]
        self.assertCountEqual(
            [p.args[:5] for p in settings if p.args[-2:] == ("depth", "depth")], expected
        )
        self.assertIn(Policy("ratelevel", (96, 96, 8, 2, 8, "margin", "depth")), settings)
        self.assertNotIn(Policy("ratelevel", (64, 84, 4, 2, 8, "delay", "depth")), settings)
        for rate in RATES:
            cfg = normalized_config(self.cfg, rate)
            for p in settings:
                watch, burst, *_ = level_policy(p, cfg, (2, 2)).args
                self.assertLessEqual(watch, burst)

    def test_tighter_ceiling_must_hold_at_each_rate(self):
        cheap = Policy("ratelevel", (60, 88, 3, 2, 8, "margin", "depth"))
        accurate = Policy("ratelevel", (64, 84, 4, 2, 8, "margin", "depth"))
        scores = {}
        for rate in RATES:
            scores[rate, cheap.label] = 0.3, 0.8
            scores[rate, accurate.label] = 0.2, 0.91 if rate == 2000 else 0.7
        limits = {1.0: {500: 0.9, 1000: 0.9, 2000: 0.9}, 0.8: {500: 0.8, 1000: 0.8, 2000: 0.75}}
        chosen = constrained(scores, [cheap, accurate], limits)
        self.assertEqual(chosen, {(1.0, "ratelevel"): cheap})

    def test_identical_bottleneck_thresholds_can_have_different_upstream_costs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "config.yaml").write_text(yaml.safe_dump(self.cfg))
            folder = root / "2000" / "growth"
            run = folder / "tune-121"
            run.mkdir(parents=True)
            (run / "trains.csv").write_text("kind,first_seq,count\nbackground,1,4\n")
            (run / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n"
            )
            with (run / "queue_trace.csv").open("w") as stream:
                stream.write(
                    "switch_id,egress_port,port_seq,egress_ts_us,qdepth,ipv4_bytes,ptt_bytes\n"
                )
                for switch in (1, 2):
                    for i, (t, q) in enumerate(((0, 0), (5000, 32), (5001, 34), (10000, 96)), 1):
                        stream.write(
                            f"{switch},2,{i},{t},{q if i < 4 or switch == 2 else 0},288,0\n"
                        )
            base = Policy("levelgated", (32, 88, 4, 2, 8))
            same = Policy("ratelevel", (*base.args, "depth", "depth"))
            different = Policy("ratelevel", (64, 88, 4, 2, 8, "margin", "depth"))
            rows = list(
                score_run(run, self.cfg, 2000, 121, [base, different], (50,), deployed=self.cfg)
            )
            write_csv(folder / "tuning-121.csv", [dict(rows[0]._asdict(), policy=base.label)])
            actual = score_trace(root, 2000, "growth", 121, [same, different])
            self.assertEqual(actual, [(r.mae, r.extra_bytes, r.original_bytes) for r in rows])
            self.assertEqual(rows[0].mae, rows[1].mae)
            self.assertNotEqual(rows[0].extra_bytes, rows[1].extra_bytes)
