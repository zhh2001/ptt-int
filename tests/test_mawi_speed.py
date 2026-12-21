import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from analysis.compare import write_csv
from analysis.frontier import FAMILIES
from analysis.gap_model import group
from analysis.mawi import MODES
from analysis.mawi_speed import (
    SPEEDS,
    cells,
    compare,
    costs,
    daily,
    filter_triplets,
    observations,
)
from analysis.reconstruction import Dequeue
from analysis.replay import Replay, Trace
from experiments.mawi import SIZE
from experiments.mawi_speed import DRAIN, FACTORS, SpeedTraffic, Trial, orders
from experiments.transfer import RATES


class SpeedTests(unittest.TestCase):
    def test_positions_and_orders_are_balanced_and_repeatable(self):
        ids = [(date, segment) for date in range(5) for segment in range(10)]
        rows = list(orders(ids))
        self.assertEqual(rows, list(orders(ids)))
        self.assertEqual(len(rows), 450)
        for subset in group(rows, "date", "segment", "kind").values():
            self.assertEqual({r["position"] for r in subset}, {1, 2, 3})
            self.assertEqual({r["service_pps"] for r in subset}, set(RATES))
        triples = group(rows, "date", "segment", "service_pps")
        counts = Counter(tuple(r["kind"] for r in data) for data in triples.values())
        self.assertEqual(len(counts), 6)
        self.assertEqual(set(counts.values()), {25})

    def test_replay_rescales_every_gap_and_waits_after_last_packet(self):
        offsets = [i // 2 for i in range(SIZE)]
        base = Trial("fast", 1, SIZE, 3, 1, 1.3, 1.0, 108)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_csv(root / "orders.csv", orders([(1, 3)]))
            with patch(
                "experiments.mawi_speed.read_segments", return_value={3: (base, offsets)}
            ):
                traffic = SpeedTraffic(1, 2000, root=root)
        self.assertEqual(len(traffic.arrivals), 3 * SIZE)
        for t in traffic.trains:
            start = t.first_seq - 1
            times = [x * 2000 for x, _ in traffic.arrivals[start : start + SIZE]]
            for i, x in enumerate(times):
                self.assertAlmostEqual(x - times[0], offsets[i] * FACTORS[t.kind])
            if start:
                self.assertAlmostEqual(times[0] - traffic.arrivals[start - 1][0] * 2000, DRAIN)

    @staticmethod
    def trial_data():
        trains, points = [], []
        for seg in (1, 2):
            for pos, speed in enumerate(SPEEDS, 1):
                start = len(points)
                trains.append(
                    Trial(speed, start + 1, SIZE, seg, pos, 1.4, FACTORS[speed], 108)._asdict()
                )
                for i in range(SIZE):
                    q = 96 if i in (5, 12) and (seg == 1 or speed != "slow") else 0
                    seq = len(points) + 1
                    points.append(Dequeue(2, 2, seq, seq * 1000, q, None))
        trace = Trace(points, points, len(points) * 576, 0)
        cfg = {"queue": {"event_threshold_packets": 96, "release_threshold_packets": 64}}
        return trains, trace, cfg

    def test_first_crossing_and_complete_triplets_use_observed_depth(self):
        trains, trace, cfg = self.trial_data()
        rows = observations(trains, trace, cfg)
        self.assertEqual([r["paired"] for r in rows], [True] * 3 + [False] * 3)
        self.assertEqual(rows[0]["crossings"], 2)
        self.assertEqual(rows[1]["first_crossing"], SIZE + 6)
        self.assertIsNone(rows[-1]["first_crossing"])
        with self.assertRaisesRegex(ValueError, "each speed"):
            observations(trains[:-1], trace, cfg)

    def test_short_gap_excludes_that_triplet_only_at_its_own_rate(self):
        trials = [
            {
                "date": 1,
                "service_pps": rate,
                "segment": 3,
                "speed": speed,
                "idle_us": gap if speed == "fast" else 120000,
            }
            for rate, gap in zip(RATES, (None, 100000, 99999), strict=True)
            for speed in SPEEDS
        ]
        rows = filter_triplets(trials, trials, 100000)
        self.assertEqual(len(rows), 6)
        self.assertEqual({r["service_pps"] for r in rows}, {500, 1000})

    def test_internal_gaps_at_either_hop_exclude_the_full_triplet(self):
        trains, trace, cfg = self.trial_data()
        for hop in ("upstream", "bottleneck"):
            points = [
                p._replace(egress_ts_us=p.egress_ts_us + 99000 * (i >= 70))
                for i, p in enumerate(trace.upstream)
            ]
            data = observations(trains, trace._replace(**{hop: points}), cfg)
            self.assertEqual(data[0][f"{hop}_gap_seq"], 71)
            self.assertEqual(data[0][f"{hop}_gap_us"], 100000)
            trials = [dict(r, date=1, service_pps=500, idle_us=120000) for r in data]
            self.assertEqual(len(filter_triplets(trials, trials, 100000)), 6)
            rows = filter_triplets(trials, trials, 100000, check_internal=True)
            self.assertEqual([r["segment"] for r in rows], [2, 2, 2])

    def test_cost_includes_trials_that_miss_and_mixes_whole_settings(self):
        trains, trace, cfg = self.trial_data()
        trials = observations(trains, trace, cfg)
        n = len(trace.bottleneck)
        runs = {
            "a": Replay([], [0] * n, []),
            "b": Replay([], [0] * (n - SIZE) + [20] * SIZE, []),
        }
        plans = {
            (f"{mode}-50", family): {"a": 0.75, "b": 0.25}
            for mode in MODES
            for family in FAMILIES
        }
        charges = [
            dict(date=1, service_pps=500, **r)
            for r in costs(trials, runs, plans, trace.original_bytes)
        ]
        rows = {r["window_ms"]: r for r in cells([], charges) if r["speed"] == "slow"}
        self.assertAlmostEqual(rows["run"]["gated"], 100 * 5 / (2 * 576))
        self.assertEqual(rows["paired"]["gated"], 0)

    def test_fast_minus_slow_is_paired_before_equal_rate_averaging(self):
        inputs = []
        for rate in RATES:
            rows = []
            for i in range(3 if rate == 500 else 1):
                for family in FAMILIES:
                    for speed in SPEEDS:
                        value = 4 if family == "ratelevel" else 1
                        if speed == "fast" and rate == 500:
                            value += 6 if family == "ratelevel" else 3
                        rows.append(
                            {"segment": i, "family": family, "speed": speed, "upper": value}
                        )
            inputs.extend(compare(rows, 1, rate, "matched", "joint", "upper"))
        result = {r["speed"]: r for r in daily(inputs) if r["service_pps"] == "all"}
        self.assertEqual(result["fast-slow"]["segments"], 5)
        self.assertEqual(result["fast-slow"]["difference"], 1)
        self.assertEqual(result["fast"]["difference"], 4)
        self.assertEqual(result["slow"]["difference"], 3)


if __name__ == "__main__":
    unittest.main()
