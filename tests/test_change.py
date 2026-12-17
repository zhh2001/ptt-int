import copy
import tempfile
import unittest
from pathlib import Path

import yaml

from analysis.compare import ABLATIONS, FAMILIES, Result, matched_variants, report, tune
from analysis.model import Port
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Sampler, candidates, online_policy
from collector.ptt_headers import parse_reason_name
from control.generate_p4_params import ROOT, parameters
from experiments.confirm import CONFIRM_SEEDS, freeze
from experiments.workload import (
    CHANGE_TEST_SEEDS,
    CHANGE_TUNE_SEEDS,
    TEST_SEEDS,
    TUNE_SEEDS,
)


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())

    def test_optional_thresholds_and_reason_codes(self):
        original = yaml.safe_load((ROOT / "config/default.yaml").read_text())
        self.assertNotIn("CHANGE_QUIET", parameters(original))
        self.assertEqual(parameters(self.cfg)["CHANGE_FALL"], 8)
        self.assertEqual([parse_reason_name(i) for i in (5, 6, 7)], ["INITIAL", "RISE", "FALL"])
        for key, value in (
            ("quiet_packets", 1),
            ("watch_packets", 0),
            ("fall_packets", 2),
            ("fall_packets", 129),
            ("quiet_packets", 129),
            ("extra", 0),
        ):
            cfg = copy.deepcopy(self.cfg)
            cfg["change"][key] = value
            with self.assertRaises(ValueError):
                parameters(cfg)

    def test_skipped_points_obey_directional_error_limits(self):
        port = Port()
        for i in range(512):
            q = (i * 3) % 115
            if i % 2:
                q -= min(q, 4)
            emit, _, _ = port.step(q, i * 1200, self.cfg)
            diff = q - (port.report_code - 1)
            if emit:
                self.assertEqual(diff, 0)
            else:
                self.assertLess(diff, (3, 2, 1)[port.state])
                self.assertGreater(diff, -8)

    def test_replaying_old_masks_ignores_capture_configuration(self):
        masked = Sampler(Policy("ptt", (4, 16)), self.cfg)
        adaptive = Sampler(online_policy(self.cfg), self.cfg)
        points = [Dequeue(2, 2, i + 1, i, q, None) for i, q in enumerate([0, 2, 3, 6, 0])]
        self.assertEqual([masked.step(p) for p in points], [True, False, False, False, False])
        self.assertEqual([adaptive.step(p) for p in points], [True, False, True, True, False])
        self.assertIn("change", self.cfg)

    def test_directional_control_and_fixed_thresholds(self):
        static = Sampler(Policy("levelasym", (10, 30, 4, 2, 8)), self.cfg)
        flat = Sampler(Policy("directional", (4, 8)), self.cfg)
        trace = [(0, 0), (10, 5000), (12, 5001), (30, 10000), (31, 10001), (24, 10002), (22, 10003)]
        pts = [Dequeue(2, 2, i + 1, t, q, None) for i, (q, t) in enumerate(trace)]
        self.assertEqual([flat.step(p) for p in pts], [True, True, False, True, False, False, True])
        self.assertEqual([static.step(p) for p in pts], [True, True, True, True, True, False, True])

    def test_fresh_splits_and_matched_candidate_sets(self):
        self.assertFalse(set(CHANGE_TUNE_SEEDS) & set(CHANGE_TEST_SEEDS))
        self.assertFalse(set(CHANGE_TUNE_SEEDS + CHANGE_TEST_SEEDS) & set(TEST_SEEDS + TUNE_SEEDS))
        self.assertTrue(
            set(CONFIRM_SEEDS).isdisjoint(
                CHANGE_TUNE_SEEDS + CHANGE_TEST_SEEDS + TUNE_SEEDS + TEST_SEEDS
            )
        )
        grid = set(candidates(self.cfg))
        self.assertIn(online_policy(self.cfg), grid)
        for policy in grid:
            if policy.name == "asym":
                n, f, q, w, d = policy.args
                self.assertIn(Policy("adaptive", (n, f, q, w)), grid)
                self.assertIn(Policy("earlyasym", (n, f, q, 1, d)), grid)
                self.assertIn(Policy("binaryasym", (n, f, q, q, d)), grid)

    def test_reference_is_the_tuned_variant_for_all_windows(self):
        ref = online_policy(self.cfg)
        baseline = Policy("delta", (3,))
        rows = [
            Result(41, p, w, 1000, 9, 1, 1, 1, mae, None, None)
            for w in (50, 10)
            for p, mae in ((ref, 1), (baseline, 2))
        ]
        families = ABLATIONS + FAMILIES
        chosen = tune(rows, 50, families=families)
        # Supply the two unbudgeted references as well.
        rows.extend(
            [
                r._replace(policy=Policy(name))
                for r in rows
                if r.policy == ref
                for name in ("full", "reactive")
            ]
        )
        output = list(report(rows, chosen, [50, 10], ref, "include", families))
        pairs = [r for r in output if r["budget_pct"] == 1 and r["policy"] == "delta-3"]
        self.assertEqual([(r["reference"], r["diff_vs_ptt"]) for r in pairs], [(ref.label, 1)] * 2)

    def test_freeze_uses_only_primary_selection_and_preserves_matched_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config.yaml").write_text(yaml.safe_dump(self.cfg))
            selection = root / "comparison.csv"
            selection.write_text(
                "primary_ms,window_ms,same_us,budget_pct,policy\n"
                "50,50,include,1.0,asym-8-16-3-2-8\n"
                "50,50,include,1.0,directional-2-8\n"
                "50,10,include,1.0,asym-2-8-4-2-8\n"
                "50,50,include,,asym-2-8-4-2-8\n"
                "50,50,include,0.9,asym-2-8-4-2-8\n"
                "50,50,exclude,1.0,asym-2-8-4-2-8\n"
            )
            cfg, chosen = freeze(root)
            anchor = Policy("asym", (8, 16, 3, 2, 8))
            self.assertEqual(online_policy(cfg), anchor)
            self.assertEqual(
                chosen,
                {
                    (0.9, "asym"): Policy("asym", (2, 8, 4, 2, 8)),
                    (1.0, "asym"): anchor,
                    (1.0, "directional"): Policy("directional", (2, 8)),
                },
            )
            variants = matched_variants(anchor)
            self.assertEqual(variants[0], anchor)
            self.assertIn(Policy("adaptive", (8, 16, 3, 2)), variants)
            self.assertIn(Policy("directional", (3, 8)), variants)
            self.assertTrue(set(variants).issubset(candidates(cfg)))
            selection.write_text("primary_ms,window_ms,same_us,budget_pct,policy\n")
            with self.assertRaisesRegex(ValueError, "no asymmetric"):
                freeze(root)
