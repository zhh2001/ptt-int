import itertools
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from analysis.reconstruction import CLOCK_MASK, Dequeue
from analysis.recovery import TEST_SEEDS as RECOVERY_SEEDS
from analysis.transfer import scaled_window, trace_statistics, windows_for
from experiments.stress import KINDS, TUNE_SEEDS
from experiments.transfer import (
    MIXES,
    RATES,
    TEST_SEEDS,
    MixedTraffic,
    collect_runs,
    schedule,
)
from experiments.workload import SERVICE_PPS


class TransferTests(unittest.TestCase):
    def test_schedule_is_complete_and_independent(self):
        self.assertTrue(set(TEST_SEEDS).isdisjoint(RECOVERY_SEEDS + TUNE_SEEDS))
        rows = list(schedule())
        self.assertEqual(rows, list(schedule()))
        cells = [(r["seed"], r["rate"], r["mix"]) for r in rows]
        self.assertCountEqual(cells, itertools.product(TEST_SEEDS, RATES, MIXES))
        self.assertNotEqual([r[1:] for r in cells[:9]], [r[1:] for r in cells[9:18]])

    def test_mixes_preserve_targets_and_near_misses(self):
        for seed in TEST_SEEDS:
            targets = []
            for mix, counts in MIXES.items():
                trains = MixedTraffic(mix, seed, SERVICE_PPS).trains
                high = Counter(t.kind for t in trains if t.target >= 96)
                self.assertEqual(tuple(high[kind] for kind in KINDS), counts)
                self.assertCountEqual((t.kind for t in trains if t.target < 96), KINDS)
                targets.append([(t.target, t.background_pps, t.buildup_ms) for t in trains])
            self.assertTrue(all(plan == targets[0] for plan in targets))

    def test_rate_scales_time_and_keeps_both_packet_streams(self):
        for mix in MIXES:
            source = MixedTraffic(mix, TEST_SEEDS[0], SERVICE_PPS)
            for rate in RATES:
                traffic = MixedTraffic(mix, TEST_SEEDS[0], rate)
                self.assertEqual(sum(t.count for t in traffic.trains), len(traffic.arrivals))
                self.assertEqual(
                    traffic.arrivals, [(t * (SERVICE_PPS / rate), bg) for t, bg in source.arrivals]
                )
                for a, b in zip(source.trains, traffic.trains, strict=True):
                    self.assertEqual((a.first_seq, a.count), (b.first_seq, b.count))
                    self.assertEqual(b.service_pps, rate)
                    self.assertEqual(a.background_pps * rate, b.background_pps * SERVICE_PPS)
                    self.assertEqual(a.buildup_ms * SERVICE_PPS, b.buildup_ms * rate)

    def test_scaled_window_is_supplemental_and_keeps_crossing_out(self):
        queue = {"release_threshold_packets": 64, "event_threshold_packets": 96}
        for rate in RATES:
            windows = windows_for(rate)
            self.assertEqual(windows[:3], (50, 10, 25))
            self.assertEqual(len(windows), len(set(windows)))
            step = 1_000_000 // rate
            points = [
                Dequeue(
                    2,
                    2,
                    i + 1,
                    (CLOCK_MASK + (i - 50) * step) & CLOCK_MASK,
                    96 if i == 100 else 70,
                    None,
                )
                for i in range(101)
            ]
            rows = {r["window_ms"]: r for r in trace_statistics(points, queue, rate)}
            self.assertEqual(rows[50]["points"], rate // 20)
            scaled = rows[scaled_window(rate)]
            self.assertEqual(scaled["points"], 50)
            self.assertEqual(scaled["busy_gap_us"], step)
            self.assertEqual(sum(r["scaled"] for r in rows.values()), 1)

    def test_incomplete_capture_retries_the_same_traffic_only_once(self):
        cell = next(schedule())
        timeout = subprocess.TimeoutExpired(["ip", "netns", "exec", "t1h2", "tcpdump"], 10)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "config.yaml").write_text("{}")
            path = root / str(cell["rate"]) / cell["mix"] / f"test-{cell['seed']}"

            def timed_out(directory, *args, **kwargs):
                directory.mkdir(parents=True)
                raise timeout

            with (
                patch("experiments.transfer.collect", side_effect=timed_out) as collect,
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                collect_runs(root, [cell])
            self.assertTrue(path.with_name(f"failed-{path.name}").is_dir())
            self.assertEqual(collect.call_count, 2)
            self.assertEqual(collect.call_args_list[0], collect.call_args_list[1])
            self.assertEqual(collect.call_args.kwargs["service_pps"], cell["rate"])
            with (
                patch(
                    "experiments.transfer.collect",
                    side_effect=subprocess.TimeoutExpired(["p4ctl"], 10),
                ) as collect,
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                collect_runs(root, [cell])
            self.assertEqual(collect.call_count, 1)
