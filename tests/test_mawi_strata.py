import unittest
from unittest.mock import patch

from analysis.mawi import MODES
from analysis.mawi_strata import crossings, date_gaps, strata, summarize
from analysis.reconstruction import Dequeue
from analysis.replay import Replay
from experiments.transfer import RATES


def observations(rate, segment, factor, gap, date=1):
    for family, value in (("gated", 1), ("ratelevel", 1 + gap)):
        yield {
            "date": date,
            "study": "matched",
            "window_ms": "joint",
            "family": family,
            "service_pps": rate,
            "segment": segment,
            "dilation": factor,
            "lower": 0,
            "upper": value,
            "mae": value,
        }


def gaps(rows, rate="all"):
    return {
        (r["analysis"], r["stratum"]): r
        for r in date_gaps(strata(rows))
        if r["metric"] == "upper" and r["service_pps"] == rate
    }


class MawiStrataTests(unittest.TestCase):
    def test_crossing_sets_segment_while_history_precedes_the_segment(self):
        queue = {
            "capacity_packets": 128,
            "release_threshold_packets": 64,
            "event_threshold_packets": 96,
        }
        prefix = [Dequeue(2, 2, seq, seq * 1000, 0, 0) for seq in range(1, 255)]
        runs = {}
        for policy, sample in (("a", None), ("b", 66)):
            points = prefix + [
                Dequeue(2, 2, 255, 300000, 62, 62),
                Dequeue(2, 2, 256, 344000, 66, sample),
                Dequeue(2, 2, 257, 345000, 96, 96),
            ]
            runs[policy] = Replay(points, [], [])
        plans = {}
        for mode in MODES:
            plans[f"{mode}-50", "gated"] = {"a": 0.25, "b": 0.75}
            plans[f"{mode}-50", "ratelevel"] = {"b": 1.0}
        data = (None, None, None, [1.0, 1.2], runs)
        with patch("analysis.mawi_strata.replay_date", return_value=data):
            rows = list(crossings(None, {"queue": queue}, plans, 1, 500))
        self.assertEqual(
            {(r["seq"], r["segment"], r["dilation"]) for r in rows}, {(257, 2, 1.2)}
        )
        for row in rows:
            scale = 0.25 if row["family"] == "gated" else 0
            scale *= {50: 0.5, 10: 1, "joint": 0.75}[row["window_ms"]]
            self.assertEqual(row["upper"], 3 * scale)
            self.assertEqual(row["lower"], scale)
            self.assertEqual(row["mae"], 4 * scale)

    def test_missing_stratum_removes_date_only_from_conditional_means(self):
        rows = []
        for rate in RATES:
            rows.extend(observations(rate, 1, 1.2, 2))
            if rate != 500:
                rows.extend(observations(rate, 2, 1, -1))
        values = gaps(rows)
        self.assertEqual({k for k, _ in values}, {"contribution"})
        self.assertAlmostEqual(values["contribution", "total"]["difference"], 1)
        self.assertEqual(gaps(rows, 500)["contribution", "base"]["difference"], 0)

    def test_intersection_precedes_rate_means_and_keeps_distinct_denominators(self):
        rows = []
        for rate in RATES:
            rows.extend(observations(rate, 1, 1, 0))
            rows.extend(observations(rate, 2, 1.5, 4))
        rows.extend(observations(500, 3, 1, 6))
        values = gaps(rows)
        self.assertEqual(values["paired", "base"]["difference"], 1)
        self.assertEqual(values["paired", "contrast"]["difference"], 3)
        self.assertEqual(values["common", "contrast"]["difference"], 4)
        self.assertEqual(values["common", "base"]["base_events"], 3)
        self.assertEqual(values["paired", "base"]["base_events"], 4)
        cell = gaps(rows, 500)
        self.assertAlmostEqual(cell["contribution", "stretched"]["difference"], 4 / 3)
        self.assertAlmostEqual(cell["contribution", "base"]["difference"], 2)
        self.assertAlmostEqual(cell["contribution", "total"]["difference"], 10 / 3)

    def test_paired_contrast_resamples_and_omits_whole_dates(self):
        rows = []
        for date in (1, 2, 3):
            for rate in RATES:
                rows.extend(observations(rate, 1, 1, date, date))
                rows.extend(observations(rate, 2, 1.5, date * 3, date))
        daily = [
            r
            for r in date_gaps(strata(rows))
            if r["analysis"] == "paired"
            and r["metric"] == "upper"
            and r["service_pps"] == "all"
            and r["stratum"] == "contrast"
        ]
        (summary,) = summarize(daily)
        self.assertEqual(summary["dates"], 3)
        self.assertEqual(summary["difference"], 4)
        self.assertEqual((summary["lo95"], summary["hi95"]), (2, 6))
        self.assertEqual((summary["loo_min"], summary["loo_max"]), (3, 5))


if __name__ == "__main__":
    unittest.main()
