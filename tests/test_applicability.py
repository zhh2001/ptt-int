import unittest

from analysis.applicability import account, changes, prior_errors, split_window
from analysis.gap_model import fit, folds, mean, validate, validation_scores, weights
from analysis.reconstruction import Dequeue
from analysis.replay import Replay


def point(i, time, q, sample=None):
    return Dequeue(2, 2, i, time, q, sample)


class AccountingTests(unittest.TestCase):
    def test_segment_boundaries_and_signed_changes(self):
        crossing = point(7, 50000, 96)
        window = [
            (point(i, t, q), None)
            for i, (t, q) in enumerate(
                [
                    (0, 1),
                    (24999, 5),
                    (25000, 70),
                    (39999, 60),
                    (40000, 82),
                    (50000, 95),
                ],
                1,
            )
        ]
        self.assertEqual(
            split_window(crossing, window),
            {"first25": [0, 1], "next15": [2, 3], "last10": [4, 5]},
        )
        values = changes([p for p, _ in window], [2, 3, 4])
        self.assertEqual(values, {"growth": 6, "volatility": 16})

    def test_prior_report_and_immediate_correction(self):
        run = Replay(
            [
                point(1, 0, 5, 5),
                point(2, 1, 3),
                point(3, 2, 9, 9),
                point(4, 3, 10),
                point(5, 4, 20, 20),
            ],
            [],
            [0, 0, 1, 1, 2],
        )
        prior = prior_errors(run)
        self.assertEqual(prior, [0, -2, 4, 1, 11])
        a = account(run, prior, [1, 2, 3, 4], 5)
        self.assertAlmostEqual(a["carry"] - a["corrected"], 3 / 5)
        self.assertEqual(a["quiet_over"], 2 / 5)
        self.assertEqual(a["watch_under"], 1 / 5)
        self.assertEqual(a["watch_corrected"], 4 / 5)
        self.assertEqual(a["burst_corrected"], 11 / 5)
        self.assertEqual(a["samples"], 2)


class GapModelTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {
                "mode": "single",
                "workload": w,
                "seed": seed,
                "kind": "train",
                "service_pps": rate,
                "seq": i,
                "segment": s,
                "growth": x,
                "volatility": v,
                "gap": rate / 1000 + 2 * x - v,
            }
            for w, seeds in (("first", (1, 2)), ("second", (3, 4)))
            for seed in seeds
            for rate in (500, 1000)
            for s in ("first25", "next15", "last10")
            for i, (x, v) in enumerate(((0, 1), (1, 1), (-1, 2)))
        ]

    def test_equal_mass_for_workloads_after_holdout(self):
        for seed, train, test in folds(self.rows, "seed"):
            self.assertEqual({r["seed"] for r in test}, {seed})
            self.assertEqual({r["service_pps"] for r in test}, {500, 1000})
            self.assertNotIn(seed, {r["seed"] for r in train})
            self.assertAlmostEqual(
                mean((r["workload"] == "first" for r in train), weights(train)), 0.5
            )

    def test_segment_fit_and_held_out_totals(self):
        coefficients, predictions = validate(self.rows)
        for model in coefficients:
            self.assertAlmostEqual(model["growth"], 2)
            self.assertAlmostEqual(model["volatility"], -1)
            self.assertAlmostEqual(model["intercept"], model["service_pps"] / 1000)
        self.assertEqual(len(predictions), 2 * len(self.rows) // 3)
        for row in validation_scores(predictions):
            if row["model"] == "queue":
                self.assertAlmostEqual(row["mae"], 0)
                self.assertAlmostEqual(row["rmse"], 0)
            else:
                self.assertGreater(row["mae"], 0)

    def test_fold_excludes_outcomes_from_the_held_out_workload(self):
        changed = [
            dict(r, gap=100) if r["workload"] == "first" else r for r in self.rows
        ]

        def extract(data):
            return [r["queue"] for r in validate(data)[1] if r["held_out"] == "first"]

        self.assertTrue(extract(self.rows))
        self.assertEqual(extract(self.rows), extract(changed))

    def test_singular_fit(self):
        with self.assertRaises(ValueError):
            fit([dict(r, volatility=0) for r in self.rows])
