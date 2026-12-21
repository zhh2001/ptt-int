import unittest
from pathlib import Path
from statistics import fmean

import yaml

from analysis.budgets import sampler_config
from analysis.floor import tune_scores, window_scores
from analysis.frontier import Point, frontier
from analysis.reconstruction import Dequeue, measure_events
from analysis.replay import Policy, Trace, replay
from analysis.window_tuning import LOOKBACKS, add_penalties, average_runs, choose


class WindowTuningTests(unittest.TestCase):
    def test_nested_windows_share_emissions_and_match_full_replay(self):
        cfg = yaml.safe_load(Path("config/change.yaml").read_text())
        # Two events, a departure exactly 10 ms before crossing, and a timestamp tie.
        times = [
            0,
            10000,
            20000,
            35000,
            50000,
            51000,
            60000,
            60000,
            75000,
            80000,
            85000,
            90000,
            98000,
            100000,
        ]
        q = [0, 12, 50, 72, 79, 80, 90, 96, 40, 70, 73, 75, 76, 98]
        up = [Dequeue(1, 2, i, t, i % 3, None) for i, t in enumerate(times, 1)]
        down = [Dequeue(2, 2, i, t, q[i - 1], None) for i, t in enumerate(times, 1)]
        trace = Trace(up, down, 576 * len(up), 0)
        policies = [
            Policy("gated", (2, 8, 6, 2, 8)),
            Policy("ratelevel", (20, 92, 4, 2, 8, "delay", "margin")),
        ]
        for rate in (500, 1000, 2000):
            old = list(tune_scores(trace, cfg, rate, policies))
            scores = window_scores(trace, cfg, rate, policies, LOOKBACKS)
            for policy, (label, losses, cost), original in zip(
                policies, scores, old, strict=True
            ):
                self.assertEqual((label, losses[50], cost), original)
                run = replay(trace, policy, sampler_config(cfg, rate, policy))
                events = list(
                    measure_events(run.points, cfg["queue"], LOOKBACKS, include_same_us=True)
                )
                self.assertEqual(len(events), 6)
                for ms in LOOKBACKS:
                    self.assertEqual(
                        losses[ms], fmean(e.mae_packets for _, t, e in events if ms == t)
                    )
                self.assertEqual(cost, 100 * sum(run.extra_bytes) / trace.original_bytes)

    def test_average_runs_keeps_the_three_objectives_separate(self):
        runs = [
            [("gated", {50: 1, 25: 4, 10: 2}, 0.75)],
            [("gated", {50: 3, 25: 2, 10: 0}, 1.25)],
        ]
        [row] = average_runs(500, runs)
        self.assertEqual([row[f"mae{t}"] for t in LOOKBACKS], [2, 3, 1])
        self.assertEqual(row["cost"], 1)

    def test_cap_stops_at_plateau_and_all_objectives_share_matched_budget(self):
        points = {
            (50, "gated"): [Point(0.8, 3, "a"), Point(1.2, 1, "b")],
            (10, "gated"): [Point(0.8, 0, "a"), Point(1.2, 0, "b")],
        }
        rows = list(choose(points))

        def selected(plan):
            return {r["policy"]: r["probability"] for r in rows if r["plan"] == plan}

        self.assertEqual(selected("matched-50"), {"a": 1})
        self.assertEqual(selected("matched-10"), {"a": 1})
        self.assertEqual(selected("cap-10"), {"a": 1})
        self.assertEqual(selected("tiecap-10"), {"a": 0.5, "b": 0.5})
        self.assertEqual(selected("tiesingle-10"), {"a": 1})

    def test_secondary_keeps_better_middle_setting_only_on_primary_ties(self):
        a = Point(0.5, 2, "a")
        b = Point(1, 1, "b")
        c = Point(1.5, 0, "c")
        worse = Point(1, 1.00000001, "d")
        other = Point(1, 1, "e")
        secondary = {"a": 3, "b": 1, "c": 2, "d": 0, "e": 2}
        choices = [a, b, c, worse, other]
        self.assertEqual(frontier(choices), [a, c])
        self.assertEqual(frontier(choices, secondary=secondary), [a, b, c])
        self.assertEqual(frontier([a, worse, c], secondary=secondary), [a, c])

    def test_single_breaks_a_short_window_tie_before_minimizing_bytes(self):
        points = {
            (50, "gated"): [Point(0.9, 2, "a"), Point(1, 1, "b")],
            (10, "gated"): [Point(0.9, 0, "a"), Point(1, 0, "b")],
        }
        rows = {r["plan"]: r for r in choose(points)}
        self.assertEqual(rows["single-10"]["policy"], "a")
        self.assertEqual(rows["tiesingle-10"]["policy"], "b")

    def test_window_penalties_are_paired_and_can_be_negative(self):
        rows = [
            dict(
                plan=f"cap-{t}",
                family="gated",
                seed=seed,
                kind="k",
                service_pps=500,
                mae50=seed * t,
                mae25=0,
                mae10=1,
            )
            for t in LOOKBACKS
            for seed in (1, 2)
        ]
        add_penalties(rows)
        self.assertEqual([r["penalty50"] for r in rows], [0, 0, -25, -50, -40, -80])
        self.assertTrue(all(r["penalty10"] == 0 for r in rows))
