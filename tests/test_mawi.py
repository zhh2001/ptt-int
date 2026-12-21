import struct
import tempfile
import unittest
from collections import Counter
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from analysis.mawi import FIELDS, score_record, summarize
from analysis.queue_queries import threshold_scores
from experiments.joint import schedule
from experiments.mawi import (
    DRAIN,
    LIMIT,
    LOAD,
    PILOT,
    SEGMENTS,
    SIZE,
    TEST,
    TUNE,
    MawiTraffic,
    arrivals,
    peak,
    segments,
    stretch,
)
from experiments.transfer import RATES


class MawiTests(unittest.TestCase):
    def test_pcap_prefix_keeps_direction_order_and_timestamp_ties(self):
        trace = BytesIO()
        trace.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 96, 1))
        a, b = b"a" * 6, b"b" * 6
        for usec, direction in [
            (1, a + b),
            (5, b + a),
            (4, b + a),
            (5, b + a),
            (8, a + b),
            (11, b + a),
            (20, a + b),
            (21, a + b),
            (22, a + b),
        ]:
            trace.write(struct.pack("<4I", 2, usec, 14, 128))
            trace.write(direction + b"xx")
        trace.seek(0)
        times, info = arrivals(trace, count=6)
        self.assertEqual(times, [2_000_005] * 3 + [2_000_011])
        self.assertEqual(
            info,
            {"packets": 4, "span_us": 6, "reversals": 1, "ties": 2, "max_correction_us": 1},
        )

    def test_ideal_work_resets_at_idle_and_preserves_ties(self):
        self.assertEqual(peak([0, 0, 20, 20, 20]), 3)
        self.assertEqual(stretch(list(range(SIZE))), 1)
        offsets = [i / 4 for i in range(SIZE)]
        factor = stretch(offsets)
        self.assertAlmostEqual(peak(offsets, factor), LIMIT)
        self.assertGreater(peak(offsets, factor - 1e-6), LIMIT)
        with self.assertRaisesRegex(ValueError, "simultaneous"):
            stretch([0] * (LIMIT + 1))

    def test_daily_scale_uses_the_full_prefix_then_stretches_whole_segments(self):
        times = list(range(SEGMENTS * SIZE))
        times[2] = times[1]
        times[3] = times[1]
        # The tail outside the replay sets the daily average interval to two.
        times.append(len(times) * 2)
        chunks = list(segments(times))
        self.assertEqual(len(chunks), SEGMENTS)
        for i, (train, offsets) in enumerate(chunks):
            self.assertEqual(train.first_seq, 1 + i * SIZE)
            self.assertAlmostEqual(train.original_peak, SIZE - (SIZE - 1) / (2 * LOAD))
            self.assertAlmostEqual(train.final_peak, LIMIT)
            self.assertAlmostEqual(offsets[0], 0)
        first = chunks[0][1]
        self.assertEqual(first[1:4], [first[1]] * 3)
        self.assertAlmostEqual(first[4], 4 * first[1])

    def test_all_rates_keep_packet_counts_and_gaps_in_service_intervals(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            times = range(SEGMENTS * SIZE)
            (root / "1.txt").write_text("\n".join(map(str, times)))
            for rate in RATES:
                traffic = MawiTraffic(1, rate, root=root)
                self.assertEqual(len(traffic.arrivals), SEGMENTS * SIZE)
                self.assertEqual({flow for _, flow in traffic.arrivals}, {0})
                for i in range(SIZE, len(traffic.arrivals), SIZE):
                    gap = traffic.arrivals[i][0] - traffic.arrivals[i - 1][0]
                    self.assertAlmostEqual(gap * rate, DRAIN)

    def test_each_test_date_runs_once_per_rate_with_balanced_online_policies(self):
        self.assertTrue(set(TEST).isdisjoint((*TUNE, PILOT)))
        runs = list(schedule({"mawi": TEST}))
        self.assertEqual(len(runs), 24)
        for rate in RATES:
            selected = [r for r in runs if r["service_pps"] == rate]
            self.assertEqual(sorted(r["seed"] for r in selected), list(TEST))
            self.assertEqual(
                Counter(r["family"] for r in selected), {"gated": 4, "ratelevel": 4}
            )

    def test_band_totals_and_single_level_score_use_the_same_departures(self):
        pairs = [(62, 65), (80, 78), (64, 63)]
        scores = {(50, h): row for h, row in threshold_scores(pairs, 128)}
        queue = {"release_threshold_packets": 64, "event_threshold_packets": 96}
        row = score_record(scores, 50, queue)
        self.assertAlmostEqual(row["mae"], 2)
        self.assertAlmostEqual(row["lower"], 1 / 3)
        self.assertAlmostEqual(row["upper"], 5 / 3)
        self.assertEqual(row["remaining"], 0)
        self.assertAlmostEqual(row["wrong"], 2 / 3)
        self.assertAlmostEqual(row["share_error"], 0)

    def test_date_resampling_keeps_rates_paired_and_weights_dates_equally(self):
        rows = []
        for rate in RATES:
            for date in (1, 2):
                for family in ("gated", "ratelevel"):
                    # Opposite rate effects cancel on every date.
                    diff = (1 if rate == 500 else -1 if rate == 2000 else 0) * date
                    score = 3 + (diff if family == "ratelevel" else 0)
                    rows.append(
                        dict(
                            workload="mawi",
                            study="matched",
                            window_ms="joint",
                            seed=date,
                            family=family,
                            service_pps=rate,
                            events=date,
                            stretched_events=1,
                            **dict.fromkeys(FIELDS, score),
                        )
                    )
        draws = {"mawi": [[1, 1], [2, 2]] * 2500}
        with patch("analysis.mawi.seed_draws", return_value=draws):
            values = {r["service_pps"]: r for r in summarize(rows) if r["metric"] == "mae"}
        self.assertEqual(values[500]["difference"], 1.5)
        self.assertEqual(values["all"]["events"], 9)
        self.assertEqual(values["all"]["stretched_events"], 6)
        for key in ("difference", "lo95", "hi95"):
            self.assertEqual(values["all"][key], 0)


if __name__ == "__main__":
    unittest.main()
