import tempfile
import unittest
from itertools import product
from pathlib import Path

from analysis.applicability import prior_errors
from analysis.compare import write_csv
from analysis.discreteness import event_metrics
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Replay
from analysis.update_timing import (
    FAMILIES,
    PLANS,
    SAMPLERS,
    SEGMENTS,
    paired_means,
    settings,
    sharing,
    summarize,
    totals,
)


def score(reports):
    points = [
        Dequeue(2, 2, i + 1, i * 10000, q, q if i in reports else None)
        for i, q in enumerate((5, 7, 6, 8, 4, 7))
    ]
    run = Replay(points, [], [0, 0, 1, 1, 2, 2])
    segments = {"first25": [1, 2], "next15": [3], "last10": [4, 5]}
    return event_metrics(run, prior_errors(run), segments)


class UpdateTimingTests(unittest.TestCase):
    def test_frozen_settings_exclude_other_plans_and_reject_mixtures(self):
        grid = {f: Policy(f) for f in SAMPLERS}
        rows = [
            dict(service_pps=500, plan=plan, family=f, policy=f, probability=1, tune_cost=0.9)
            for plan, f in sorted(PLANS)
        ]
        rows.append(dict(rows[0], plan="matched-50", probability=0.4))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_csv(folder / "plans.csv", rows)
            plans, _ = settings(folder, grid, 500)
            self.assertEqual(plans["single-50", "epoch"], {Policy("epoch"): 1})
            self.assertNotIn(("matched-50", "instant"), plans)
            rows[0]["probability"] = 0.5
            write_csv(folder / "plans.csv", rows)
            with self.assertRaises(ValueError):
                settings(folder, grid, 500)

    def test_weighted_signed_errors_and_physical_counts(self):
        joint = score({0, 3, 5})
        row = totals(joint)
        self.assertEqual(row["samples"], 2)
        self.assertEqual(row["last10_samples"], 1)
        self.assertAlmostEqual(row["under"], 3 / 10)
        self.assertAlmostEqual(row["over"], 4 * (1 / 10 + 1 / 4))
        self.assertAlmostEqual(row["under"] + row["over"], joint["joint"])

    def test_specialists_supply_different_parts_of_overlapping_last_segment(self):
        joint = score({0, 3, 5})
        long = score({0, 1, 2, 3, 4})
        short = score({0, 5})
        row = sharing(joint, long, short)
        self.assertAlmostEqual(row["first25_separate"], 0)
        self.assertAlmostEqual(row["last10_separate"], 3 / 10 + 1 / 4)
        self.assertAlmostEqual(sum(row[s + "_extra"] for s in SEGMENTS), row["extra"])
        self.assertAlmostEqual(row["separate"] + row["extra"], joint["joint"])

    def test_same_seed_keeps_both_traces_and_rates(self):
        rows = [
            dict(workload="holds", service_pps=rate, seed=1, deployed=d, sampler=s,
                 policy=s, events=2, joint=rate / 500 * (i + 1) + j * i)
            for rate, (i, s), (j, d) in product((500, 1000), enumerate(SAMPLERS), enumerate(FAMILIES))
        ]
        pairs = list(paired_means(rows))
        overall = [r for r in summarize(pairs, seeds={"holds": [1]}) if r["workload"] == "all"]
        self.assertEqual([r["difference"] for r in overall], [2, 2, 4])
        self.assertEqual(overall[-1]["lo95"], 4)
        self.assertEqual(overall[-1]["hi95"], 4)
        for bad in (rows[:-1], rows + rows[:1]):
            with self.assertRaises(ValueError):
                list(paired_means(bad))


if __name__ == "__main__":
    unittest.main()
