import tempfile
import unittest
from pathlib import Path

from analysis.compare import Result, drawdown
from analysis.reconstruction import Dequeue
from analysis.replay import Policy
from analysis.stress import settings, transferred
from experiments.confirm import CONFIRM_SEEDS
from experiments.stress import KINDS, TEST_SEEDS, TUNE_SEEDS, Traffic, phases


class StressTests(unittest.TestCase):
    def test_splits_and_matched_offered_load(self):
        self.assertTrue(set(TUNE_SEEDS).isdisjoint(TEST_SEEDS))
        self.assertTrue(set(TUNE_SEEDS + TEST_SEEDS).isdisjoint(CONFIRM_SEEDS))
        for seed in (*TUNE_SEEDS, *TEST_SEEDS):
            common = None
            for kind in KINDS:
                traffic = Traffic(kind, seed)
                trials = [(t.target, t.background_pps, t.buildup_ms) for t in traffic.trains]
                if common is not None:
                    self.assertEqual(trials, common)
                common = trials
                self.assertEqual(sum(t[0] > 96 for t in trials), 4)
                self.assertEqual(traffic.arrivals, Traffic(kind, seed).arrivals)
                self.assertEqual(traffic.arrivals, sorted(traffic.arrivals))
                seq = 1
                for t in traffic.trains:
                    self.assertEqual(t.first_seq, seq)
                    durations = phases(kind, t.target, t.buildup_ms)
                    self.assertEqual(sum(change for _, change in durations), t.target)
                    active = sum(ms + change for ms, change in durations)
                    self.assertEqual(t.count, active + round(t.background_pps * 0.26))
                    gap = traffic.arrivals[seq - 1 + active : seq - 1 + t.count]
                    self.assertTrue(all(secondary for _, secondary in gap))
                    seq += t.count
                self.assertEqual(seq - 1, len(traffic.arrivals))

    def test_reversals_and_oscillations_have_distinct_drops(self):
        for kind, drops in zip(KINDS, ([], [-12], [-6] * 3), strict=True):
            self.assertEqual([x for _, x in phases(kind, 108, 150) if x < 0], drops)

    def test_drawdown_includes_partial_recovery_and_resets_per_window(self):
        window = [
            (Dequeue(2, 2, i, i, q, None), e)
            for i, (q, e) in enumerate([(81, 2), (86, 0), (74, 3), (83, 1), (86, 2)])
        ]
        self.assertEqual(
            drawdown(window),
            {"max_drawdown": 12, "below_peak_points": 2, "below_peak_error_sum": 4},
        )
        self.assertEqual(drawdown(window[2:])["max_drawdown"], 0)

    def test_frozen_labels_and_calibrated_choices_are_separate(self):
        anchor = Policy("asym", (8, 16, 3, 2, 8))
        fixed = Policy("levelasym", (36, 80, 3, 2, 8))
        other = Policy("levelasym", (8, 52, 3, 2, 8))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            table = root / "transfer.csv"
            table.write_text(
                "budget_pct,policy\n"
                f"0.82,{anchor.label}\n0.82,{fixed.label}\n"
                f"1.0,{anchor.label}\n1.0,{other.label}\n"
            )
            frozen = transferred(root, [anchor, fixed, other])
            self.assertEqual(frozen[0.82, "levelasym"], fixed)
            self.assertEqual(frozen[1.0, "levelasym"], other)
            with self.assertRaises(ValueError):
                transferred(root, [anchor, fixed])
        row = Result(61, anchor, 50, 1000, 7, 2, 2, 1.0, 1, None, None)
        tuning = [
            row,
            row._replace(policy=fixed, mae=2),
            row._replace(policy=other, extra_bytes=9, mae=0.1),
            row._replace(window_ms=10, extra_bytes=30),
        ]
        plans = settings(tuning, anchor, frozen)
        self.assertEqual(plans["transfer"], frozen)
        self.assertEqual(plans["cost_band"][0.7, "levelasym"], fixed)
        cheaper = row._replace(policy=other, extra_bytes=6, mae=0.1)
        unequal = row._replace(policy=Policy("levelasym", (8, 52, 4, 2, 8)), mae=0)
        self.assertNotIn("cost_band", settings([row, cheaper, unequal], anchor, frozen))
        self.assertEqual(plans["calibrated"][0.7, "levelasym"], fixed)
        self.assertEqual(plans["one_percent"][1.0, "levelasym"], other)
