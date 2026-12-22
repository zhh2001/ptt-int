import unittest
from itertools import product

from analysis.immediate_sensitivity import (
    COUNTS,
    FAMILIES,
    MODES,
    POOL,
    RATES,
    SEEDS,
    SHARES,
    evaluation_choices,
    rankings,
    select_subset,
    subset_scores,
    trace_metrics,
)
from analysis.tuning_sensitivity import pool_rates, summarize


class ImmediateSensitivityTests(unittest.TestCase):
    def test_cap_applies_to_seed_average_then_cost_and_label_resolve_ties(self):
        runs = []
        for cost in (0.8, 1, 1.2):
            runs.append(
                [
                    (f"{f}-{label}", {50: a, 10: b, 25: 0}, c)
                    for f in FAMILIES
                    for label, a, b, c in (
                        ("z", 1, 1, cost),
                        ("a", 1, 1, cost),
                        ("cheap", 0, 2, 0.9),
                        ("infeasible", 0, 0, 1.01),
                    )
                ]
            )
        original = {
            label: {"mae50": m[50], "mae10": m[10], "cost": c} for label, m, c in runs[1]
        }

        def joint(rate):
            return [
                r
                for r in select_subset(rate, runs, original)
                if r["plan"] == "single-50" and r["mode"] == "both"
            ]

        rows = joint(1000)
        for row in rows:
            self.assertEqual(row["policy"], row["family"] + "-cheap")
            self.assertEqual(row["tune_mae"], 1)
        for run in runs:
            run[:] = [t for t in run if "cheap" not in t[0]]
        self.assertEqual([r["policy"] for r in joint(500)], [f + "-a" for f in FAMILIES])

    def test_count_overruns_per_trace_on_a_complete_paired_cell(self):
        traces = [
            {
                "workload": "holds",
                "service_pps": 500,
                "seed": seed,
                "deployed": f,
                "policy": "p",
                "cost": 0.9 if f == "prompt" else 1.1,
                "mae50": 2 if f == "prompt" else 1,
                "mae10": 0,
            }
            for seed, f in product(SEEDS["holds"], FAMILIES)
        ]
        point = trace_metrics(traces)["holds", 500, "p"]
        self.assertEqual(point, {"mae50": 1.5, "mae10": 0, "cost": 1, "over": 8})
        with self.assertRaises(ValueError):
            trace_metrics(traces[1:])
        with self.assertRaises(ValueError):
            trace_metrics([traces[1], *traces[1:]])

    def test_specialists_use_their_own_windows_and_original_deployment_is_fixed(self):
        plans, scores = [], {}
        for subset, f, share in product(("original", "a"), FAMILIES, SHARES):
            label = f"{f}-{subset}-{share}"
            plans.append(
                {
                    "workload": "holds",
                    "service_pps": 500,
                    "subset": subset,
                    "mode": "both",
                    "family": f,
                    "plan": f"single-{share}",
                    "policy": label,
                }
            )
            long, short = {0: (0.5, 9), 50: (2, 1), 100: (8, 0)}[share]
            if f == "instant":
                long, short = {0: (0, 9), 50: (2, 2), 100: (8, 0)}[share]
            scores["holds", 500, label] = {
                "mae50": long,
                "mae10": short,
                "cost": share / 100,
                "over": int(share == 50),
            }
        for r in evaluation_choices(plans):
            self.assertEqual(r["joint"], r["family"] + "-original-50")
        for r in subset_scores(plans, scores):
            self.assertEqual(r["prompt_cost"], 0.5)
            self.assertEqual(r["instant_over"], 1)
            self.assertEqual(r["separate"], -0.25)
            self.assertEqual(r["extra"], 0.75)
            self.assertEqual(r["joint"], 0.5)

    def test_cross_workloads_after_pairing_rates_and_sum_exceedances(self):
        rows = []
        for name in SEEDS:
            self.assertTrue(set(POOL[name]).isdisjoint(SEEDS[name]))
            for rate, subset in product(RATES, ("original", "a", "b")):
                value = 0 if subset == "original" else (1 if subset == "a" else -1)
                rows.append(
                    {
                        "workload": name,
                        "service_pps": rate,
                        "subset": subset,
                        "mode": "single",
                        "joint": value * rate,
                        "prompt_over": 1 if value == 1 else 2,
                    }
                )
        rows.extend(list(pool_rates(rows, totals=COUNTS)))
        total = {
            r["metric"]: r
            for r in summarize(rows, modes=("single",), totals=COUNTS)
            if r["workload"] == "all"
        }
        self.assertEqual(total["joint"]["combinations"], 8)
        self.assertEqual(total["joint"]["positive"], 4)
        self.assertEqual(total["joint"]["original"], 0)
        self.assertAlmostEqual(total["joint"]["maximum"], sum(RATES) / 3)
        self.assertEqual(total["prompt_over"]["minimum"], 9)
        self.assertEqual(total["prompt_over"]["maximum"], 18)

    def test_crossed_search_uses_one_sample_for_eligibility_and_cost_ties(self):
        original, run = {}, []
        for family in FAMILIES:
            for label, old_cost, new_cost, old_loss, new_loss in [
                ("a", 0.9, 1.1, 1, 0),
                ("b", 1.1, 1.0, 0, 1),
                ("c", 0.8, 0.7, 1, 1),
                ("d", 0.6, 0.8, 1, 1),
            ]:
                name = family + "-" + label
                original[name] = {"cost": old_cost, "mae50": old_loss, "mae10": old_loss}
                run.append((name, {50: new_loss, 25: 0, 10: new_loss}, new_cost))
        chosen = list(select_subset(500, [run] * 3, original))
        self.assertEqual(len(chosen), 18)
        for r in chosen:
            suffix = {"both": "c", "error_only": "a", "cost_only": "b"}[r["mode"]]
            self.assertEqual(r["policy"], r["family"] + "-" + suffix)

    def test_ranking_counts_keep_the_same_triples_across_checks(self):
        rows = []
        for name, subset in product(SEEDS, ("original", "a", "b")):
            values = (1, -1, 1) if subset == "a" else (-1, 1, 1)
            for mode, gap in zip(MODES, values, strict=True):
                rows.append(
                    {
                        "mode": mode,
                        "workload": name,
                        "service_pps": "all",
                        "subset": subset,
                        "joint": gap,
                    }
                )
        result = {
            (r["both"], r["cost_only"], r["error_only"]): r["combinations"]
            for r in rankings(rows)
        }
        self.assertEqual(
            result, {("prompt", "instant", "prompt"): 4, ("instant", "prompt", "prompt"): 4}
        )
