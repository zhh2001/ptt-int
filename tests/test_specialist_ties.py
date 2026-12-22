import unittest
from itertools import product

from analysis.frontier import Point
from analysis.immediate_online import sharing_pairs
from analysis.specialist_ties import (
    FAMILIES,
    WINDOWS,
    bounds,
    candidate_means,
    ranges,
    references,
)
from analysis.window_tuning import specialist_ties


class SpecialistTiesTests(unittest.TestCase):
    def test_exact_minimum_under_cap_then_other_window_cost_and_label(self):
        # The last two points have lower secondary errors but fail the primary filters.
        points = [
            ("b", 0.7, 1, 4),
            ("c", 0.8, 1, 1),
            ("a", 0.8, 1, 1),
            ("d", 1.0, 1, 1),
            ("e", 1.1, 0, 0),
            ("f", 0.9, 1 + 1e-12, 0),
        ]
        for ms, other in ((50, 10), (10, 50)):
            scores = {
                (500, ms, "prompt"): [Point(c, m, p) for p, c, m, _ in points],
                (500, other, "prompt"): [Point(c, y, p) for p, c, _, y in points],
            }
            choices = specialist_ties(scores, 500, "prompt", ms)
            self.assertEqual([p.label for p in choices], ["a", "c", "d", "b"])

    def test_extrema_agree_with_enumerating_every_combination(self):
        fixed = 0.125
        losses = [(1, 4), (1, 2, 3), (2, 3), (4, 5)]
        rows = [
            {"family": f, "window_ms": ms, "mae": x}
            for (f, ms), values in zip(product(FAMILIES, WINDOWS), losses, strict=True)
            for x in values
        ]
        gaps = [(c + d - a - b) / 2 for a, b, c, d in product(*losses)]
        extra = [fixed - x for x in gaps]
        result = dict(bounds(rows, fixed))
        self.assertEqual(result["separate"], (min(gaps), max(gaps)))
        self.assertEqual(result["extra"], (min(extra), max(extra)))

    def test_label_is_fixed_across_all_seeds_and_both_deployments(self):
        cell = {"workload": "holds", "service_pps": 500}
        choices = [dict(cell, policy=p, window_ms=10) for p in ("a", "b")]
        traces = [
            dict(cell, policy=p, seed=s, deployed=d, mae10=loss, cost=1)
            for p, s, d in product(("a", "b"), (1, 2), FAMILIES)
            for loss in [int((p == "a") == (s == 1)) + int((p == "a") == (d == "prompt"))]
        ]
        means = list(candidate_means(choices, traces))
        self.assertEqual([r["mae"] for r in means], [1, 1])

    def test_each_rate_can_use_its_own_label(self):
        settings, pairs = [], []
        for rate, scale in ((500, 1), (1000, 2), (2000, 3)):
            cell = {"workload": "holds", "service_pps": rate}
            pairs.append(dict(cell, joint=0.5))
            for f, ms in product(FAMILIES, WINDOWS):
                for m in (0, scale if f == "prompt" else 2 * scale):
                    settings.append(dict(cell, family=f, window_ms=ms, mae=m))
        result = {
            r["metric"]: (r["low"], r["high"])
            for r in ranges(settings, pairs)
            if r["workload"] == "all"
        }
        self.assertEqual(result["separate"], (-2, 4))
        self.assertEqual(result["extra"], (-3.5, 2.5))

    def test_only_specialists_change_and_reference_can_outperform_or_underperform(self):
        cell = {"workload": "mawi", "service_pps": 500}
        choices, traces = [], []
        for f in FAMILIES:
            for ms, code in product(WINDOWS, ("a", "b")):
                choices.append(
                    dict(
                        cell,
                        family=f,
                        window_ms=ms,
                        joint=f + "j",
                        policy=f + code,
                        selected_cost=code == "a",
                        selected_other=code == "b",
                    )
                )
            for code, long, short, cost in (("j", 2, 2, 1), ("a", 4, 2, 0.6), ("b", 1, 1, 0.9)):
                traces.append(
                    dict(
                        cell,
                        sampler=f,
                        policy=f + code,
                        seed=1,
                        deployed="gated",
                        mae50=long,
                        mae10=short,
                        cost=cost,
                    )
                )
        for rule, extra, cost in (("cost", -1, 0.6), ("other", 1, 0.9)):
            rows = list(references(choices, traces, rule))
            (pair,) = sharing_pairs(rows, shared_trace=True)
            self.assertEqual(pair["prompt_joint"], 2)
            self.assertEqual(pair["instant_extra"], extra)
            self.assertEqual(pair["instant_specialist_cost10"], cost)
            self.assertEqual(pair["prompt_cost"], 1)
            with self.assertRaises(ValueError):
                list(sharing_pairs(rows))
            with self.assertRaises(ValueError):
                list(
                    sharing_pairs(
                        [rows[0], dict(rows[1], deployed="ratelevel")], shared_trace=True
                    )
                )
