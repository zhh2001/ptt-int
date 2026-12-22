import unittest
from pathlib import Path
from unittest.mock import patch

from analysis.frontier import Point
from analysis.mawi_immediate import (
    FAMILIES,
    KEYS,
    RATES,
    SEEDS,
    common_target,
    decompose,
    event_scores,
    frozen_settings,
    selections,
    short_ties,
)
from analysis.mawi_strata import date_gaps, summarize
from analysis.reconstruction import Dequeue
from analysis.replay import Replay


class MawiImmediateTests(unittest.TestCase):
    @staticmethod
    def scores():
        scores = {}
        for rate in RATES:
            for f in FAMILIES:
                end = 0.9 if f == "prompt" else 1.1
                scores[rate, 50, f] = [
                    Point(0.7, 2, "a"),
                    Point(end, 1, "b"),
                    Point(1.2, 2, "c"),
                ]
                scores[rate, 10, f] = [
                    Point(0.7, 0, "a"),
                    Point(end, 0, "b"),
                    Point(1.2, 0, "c"),
                ]
        return scores

    def test_positive_minimum_limits_target_but_zero_plateau_allows_matching(self):
        scores = self.scores()
        self.assertEqual(common_target(scores, 500), 0.9)
        rows = [r for r in selections(scores) if r["service_pps"] == 500]
        for f in FAMILIES:
            for share in (0, 50, 100):
                choices = [
                    r for r in rows if r["family"] == f and r["plan"] == f"matched-{share}"
                ]
                self.assertAlmostEqual(
                    sum(r["probability"] * r["tune_cost"] for r in choices), 0.9
                )
            short = {r["plan"]: r["policy"] for r in rows if r["family"] == f}
            self.assertEqual(short["single-100"], "a")
            self.assertEqual(short["tiesingle-100"], "b" if f == "prompt" else "a")

    def test_better_long_error_cannot_override_a_short_error_difference(self):
        scores = self.scores()
        scores[500, 10, "prompt"][1] = Point(0.9, 1e-12, "b")
        chosen = short_ties(scores, 500, "prompt")
        self.assertEqual(chosen["policy"], "a")
        self.assertEqual(chosen["ties"], 1)

    def test_short_tie_changes_only_local_short_specialist(self):
        def plans(folder, cfg, grid_factory):
            return {
                rate: {
                    (f"{mode}-{share}", family): {(folder.name, mode, share): 1}
                    for family in FAMILIES
                    for mode in ("matched", "cap", "single", "tiesingle")
                    for share in (0, 50, 100)
                }
                for rate in RATES
            }

        with patch("analysis.mawi_immediate.load_plans", plans):
            frozen = frozen_settings(Path("local"), Path("runs"), {})[500]
        for share in (0, 50, 100):
            mode = "tiesingle" if share == 100 else "single"
            self.assertEqual(
                frozen["mawi", "tiesingle", "prompt", share], {("local", mode, share): 1}
            )
            for source in SEEDS:
                self.assertEqual(
                    frozen[source, "single", "instant", share], {(source, "single", share): 1}
                )

    def test_two_queries_score_preceding_same_microsecond_and_use_earlier_report(self):
        queue = {
            "capacity_packets": 128,
            "event_threshold_packets": 96,
            "release_threshold_packets": 64,
        }
        points = [
            Dequeue(2, 2, 1, 0, 89, 89),
            Dequeue(2, 2, 2, 10000, 90, None),
            Dequeue(2, 2, 3, 50000, 93, None),
            Dequeue(2, 2, 4, 60000, 95, None),
            Dequeue(2, 2, 5, 60000, 96, 96),
        ]
        values = event_scores({"a": Replay(points, [], [])}, queue)
        self.assertEqual(values[5]["a"], {50: 11 / 3, 10: 5})

    def test_whole_history_loss_can_be_lower_than_the_specialist_reference(self):
        values = {"a": {50: 4, 10: 0}, "b": {50: 1, 10: 1}}
        plans = {0: {"a": 1}, 50: {"a": 0.25, "b": 0.75}, 100: {"b": 1}}
        row = decompose(values, plans)
        self.assertEqual(row["joint"], 1.25)
        self.assertEqual(row["separate"], 2.5)
        self.assertEqual(row["extra"], -1.25)

    def test_bootstrap_keeps_date_vectors_intact_across_rates(self):
        rows = []
        for date in (1, 2):
            for rate, offset in zip(RATES, (-2, 0, 2), strict=True):
                for family in FAMILIES:
                    rows.append(
                        {
                            "source": "mawi",
                            "study": "single",
                            "family": family,
                            "metric": "joint",
                            "date": date,
                            "service_pps": rate,
                            "events": date,
                            "value": 4 if family == "prompt" else 5 + date * offset,
                        }
                    )
        daily = date_gaps(rows, families=FAMILIES, keys=KEYS, counts=("events",))
        result = summarize(
            daily, families=FAMILIES, keys=(*KEYS, "service_pps"), counts=("events",)
        )
        row = next(r for r in result if r["service_pps"] == "all")
        self.assertEqual((row["events"], row["dates"]), (9, 2))
        self.assertEqual((row["difference"], row["lo95"], row["hi95"]), (1, 1, 1))
