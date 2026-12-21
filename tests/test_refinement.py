import tempfile
import unittest
from collections import Counter
from pathlib import Path

import yaml

from analysis.compare import write_csv
from analysis.floor import window_scores
from analysis.frontier import Point
from analysis.model import CLOCK_MASK
from analysis.reconstruction import Dequeue
from analysis.refinement import (
    LIMITS,
    STAGES,
    effects,
    first_stage,
    freeze_cell,
    grid,
    run_scores,
    selections,
    triggers,
    variants,
)
from analysis.replay import Policy, Trace
from analysis.window_tuning import candidates


class RefinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = yaml.safe_load(Path("config/change.yaml").read_text())

    def test_nested_limits_keep_original_triggers_and_both_rate_rules(self):
        counts = Counter(first_stage(*x) for x in LIMITS)
        self.assertEqual([counts[s] for s in STAGES], [4, 2, 12, 45])
        self.assertEqual(len(set(LIMITS)), 63)
        for q, w, f in LIMITS:
            self.assertTrue(1 <= w <= 3 <= q <= f <= 8)
        self.assertEqual(
            Counter(p.name for p in triggers(self.cfg)), {"gated": 10, "ratelevel": 1602}
        )
        base = {p for p in grid(self.cfg) if first_stage(*p.args[2:5]) == "base"}
        self.assertEqual(base, set(candidates(self.cfg)))

    def test_all_limit_triples_match_packet_replay(self):
        # Two crossings, a tie at the first crossing, low falls in BURST,
        # the release boundary, and a silence timeout across clock wrap.
        first = [0, 1, 1, 2, 31, 58, 64, 72, 76, 73, 85, 88, 90, 95, 96]
        second = [74, 68, 64, 63, 61, 60, 64, 70, 85, 92, 93, 97]
        depths = first + second
        times = (
            [0, 500, 100000]
            + list(range(105000, 160000, 5000))
            + [155000]
            + list(range(160000, 220000, 5000))
        )

        def port(sid, values):
            return [
                Dequeue(sid, 2, i, (t - 90000) & CLOCK_MASK, q, None)
                for i, (t, q) in enumerate(zip(times, values, strict=True), 1)
            ]

        trace = Trace(port(1, [q % 13 for q in depths]), port(2, depths), 576 * len(depths), 0)
        bases = [
            Policy("gated", (2, 8, 3, 2, 8)),
            Policy("ratelevel", (20, 92, 3, 2, 8, "delay", "margin")),
        ]
        for rate in (500, 1000, 2000):
            policies = [p for trigger in bases for p in variants(trigger)]
            expected = [
                (cost, mae[50], mae[10])
                for _, mae, cost in window_scores(trace, self.cfg, rate, policies, (50, 10))
            ]
            self.assertEqual(list(run_scores(trace, self.cfg, rate, bases)), expected)

    def test_tie_breaks_and_cap_apply_to_tuning_only(self):
        a, b, c = Point(0.75, 2, "a"), Point(1, 2, "b"), Point(1.25, 0, "c")
        chosen = dict(selections([b, c, a], [1.0, 1.30]))
        self.assertEqual(chosen["single-1.00"], [(a, 1)])
        self.assertEqual(chosen["cap-1.00"], [(a, 0.5), (c, 0.5)])
        self.assertEqual(chosen["cap-1.30"], [(c, 1)])

    def test_freeze_keeps_previous_choices_and_minimizes_the_two_query_mean(self):
        # The candidate added in WATCH improves the long window but hurts the joint mean.
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            write_csv(
                folder / "tuning-500.csv",
                (
                    dict(
                        policy=f"{family}-{stage}",
                        stage=stage,
                        cost=0.9,
                        mae50=long,
                        mae10=short,
                    )
                    for family in ("gated", "ratelevel")
                    for stage, long, short in (
                        ("base", 4, 1),
                        ("quiet", 2, 2),
                        ("watch", 1, 4),
                        ("full", 2, 1),
                    )
                ),
            )
            rows = list(freeze_cell(folder, 500))
        for family in ("gated", "ratelevel"):
            choices = [
                r["policy"]
                for r in rows
                if r["family"] == family and r["plan"].endswith("single-1.00")
            ]
            self.assertEqual(
                choices, [f"{family}-{stage}" for stage in ("base", "quiet", "quiet", "full")]
            )

    def test_paired_shift_subtracts_base_within_each_family(self):
        estimates = {}
        for mode in ("single", "cap"):
            for family, end in (("gated", 1), ("ratelevel", 4)):
                estimates[f"base-{mode}-1.00", family] = {"joint": 2, "cost": 1}
                estimates[f"full-{mode}-1.00", family] = {"joint": end, "cost": 1}
        changes = dict(effects(estimates))
        for mode in ("single", "cap"):
            plan = f"change-{mode}-1.00"
            self.assertEqual(changes[plan, "gated"], {"joint": -1, "cost": 0})
            self.assertEqual(changes[plan, "ratelevel"], {"joint": 2, "cost": 0})
