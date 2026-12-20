import unittest
from pathlib import Path

import yaml

from analysis.budgets import sampler_config
from analysis.replay import Policy
from analysis.watch_ablation import contrasts, crossed_plans, run_means, swap_factors


class WatchAblationTests(unittest.TestCase):
    def test_both_parameter_sources_keep_probabilities_and_horizons(self):
        cfg = yaml.safe_load(Path("config/change.yaml").read_text())
        for origin in ("gated", "fast"):
            for plan, weights in (
                ("mixture-1.00", (0.2, 0.8)),
                ("single-1.00", (1.0,)),
            ):
                rows = [
                    {
                        "service_pps": 2000,
                        "plan": plan,
                        "family": origin,
                        "policy": f"{origin}-{2**i}-16-6-2-8",
                        "probability": w,
                    }
                    for i, w in enumerate(weights)
                ]
                pairs = list(crossed_plans(rows))
                self.assertEqual(len(pairs), 2 * len(rows))
                for i, row in enumerate(rows):
                    off, on = pairs[2 * i : 2 * i + 2]
                    settings = []
                    for r, name in ((off, "gated"), (on, "fast")):
                        self.assertEqual(r["plan"], plan + "/" + origin)
                        self.assertEqual(r["family"], name)
                        self.assertEqual(r["probability"], row["probability"])
                        self.assertEqual(r["policy"], f"{name}-{2**i}-16-6-2-8")
                        args = tuple(map(int, r["policy"].split("-")[1:]))
                        settings.append(
                            sampler_config(cfg, r["service_pps"], Policy(name, args))
                        )
                    self.assertTrue(settings[1]["change"].pop("fast_watch"))
                    self.assertEqual(*settings)

    def test_controls_and_other_budgets_are_excluded(self):
        rows = [
            {"family": "gated", "plan": "mixture-0.95"},
            {"family": "ratelevel", "plan": "mixture-1.00"},
        ]
        self.assertEqual(list(crossed_plans(rows)), [])

    def test_byte_counts_sum_over_patterns_while_mae_is_averaged(self):
        base = {
            "service_pps": "all",
            "plan": "single-1.00/fast",
            "family": "gated",
            "seed": 201,
        }
        rows = [
            dict(base, kind="a", mae50=1, extra_bytes=52, miss_bytes=12),
            dict(base, kind="b", mae50=3, extra_bytes=88, miss_bytes=20),
        ]
        (result,) = run_means(rows + [dict(rows[0], service_pps=500)])
        self.assertEqual(result["mae50"], 2)
        self.assertEqual(result["extra_bytes"], 140)
        self.assertEqual(result["crossing_bytes"], 108)
        self.assertEqual(result["miss_bytes"], 32)
        swapped = swap_factors(result)
        self.assertEqual(swapped["plan"], "single-1.00/gated")
        self.assertEqual(swapped["family"], "fast")
        self.assertEqual(swap_factors(swapped), result)
        (record,) = contrasts([swapped], "fixed_trigger")
        self.assertEqual(record["plan"], "single-1.00")
        self.assertEqual(record["fixed_trigger"], "gated")
        self.assertEqual(record["mae50"], 2)
