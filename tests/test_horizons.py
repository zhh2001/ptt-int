import itertools
import unittest

import yaml

from analysis.horizons import describe, lead_shifts, segment_means, variants
from analysis.model import port_config
from analysis.replay import Policy
from control.generate_p4_params import ROOT
from experiments.epochs import CONFIRM_SEEDS
from experiments.horizons import HORIZONS, PRIMARY, RATE, SEEDS, horizon_schedule
from experiments.transfer import MIXES, TEST_SEEDS


class HorizonTests(unittest.TestCase):
    def test_schedule_pairs_mixes_with_fresh_seeds(self):
        self.assertTrue(set(SEEDS).isdisjoint(TEST_SEEDS + CONFIRM_SEEDS))
        cells = [(r["seed"], r["rate"], r["mix"]) for r in horizon_schedule()]
        self.assertCountEqual(cells, itertools.product(SEEDS, (RATE,), MIXES))

    def test_only_bottleneck_projections_change_across_four_cases(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        selected = {
            (1.0, "gated"): Policy("gated", (4, 16, 6, 2, 8)),
            (1.0, "levelgated"): Policy("levelgated", (28, 88, 3, 2, 8)),
        }
        cases = variants(cfg, selected)
        rows = {r["mode"]: r for r in describe(cases)}
        self.assertEqual(len(rows), 7)
        self.assertEqual(PRIMARY, "far")
        self.assertEqual((rows[PRIMARY]["near_us"], rows[PRIMARY]["far_us"]), (10000, 80000))
        self.assertCountEqual(
            ((rows[m]["near_us"], rows[m]["far_us"]) for m in HORIZONS),
            itertools.product((10000, 20000), (40000, 80000)),
        )
        for mode in HORIZONS:
            config, policy = cases[mode]
            self.assertEqual(policy, selected[1.0, "gated"])
            self.assertEqual(rows[mode]["epoch_us"], 2500)
            self.assertEqual(port_config(config, 1, 2)["predictor"], cfg["predictor"])
        for control, mode in (("static", "original"), ("static-fixed", "fixed")):
            self.assertEqual(cases[control][1], selected[1.0, "levelgated"])
            self.assertEqual(rows[control]["epoch_us"], rows[mode]["epoch_us"])
            self.assertIsNone(rows[control]["far_us"])
        self.assertNotIn("port_epoch", cfg)

    def test_lead_shifts_pair_events_and_keep_missing_records_undefined(self):
        def event(mode, sample, burst, window=50):
            return {
                "dataset": "transfer",
                "mix": "growth",
                "seed": 91,
                "seq": 13,
                "mode": mode,
                "window_ms": window,
                "elevated_lead_us": sample + 10,
                "elevated_sample_lead_us": sample,
                "burst_lead_us": 0,
                "burst_sample_lead_us": burst,
            }

        rows = [event("far", 40, 0), event("original", 20, None), event("far", 50, 15, 25)]
        (shift,) = lead_shifts(rows)
        self.assertEqual(shift["elevated_sample_lead_us"], 20)
        self.assertEqual(shift["burst_lead_us"], 0)
        self.assertIsNone(shift["burst_sample_lead_us"])

    def test_segment_pooling_weights_mixes_equally(self):
        parts = [
            {
                "dataset": "transfer",
                "seed": 91,
                "mode": "far",
                "mix": mix,
                "early_contribution": value,
            }
            for mix, value in (("balanced", 0), ("balanced", 2), ("growth", 5), ("turns", 3))
        ]
        rows = {r["mix"]: r["early_contribution"] for r in segment_means(parts)}
        self.assertEqual(rows["balanced"], 1)
        self.assertEqual(rows["pooled"], 3)
