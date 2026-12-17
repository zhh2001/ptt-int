import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

import yaml

from analysis.compare import Result, evaluate, paired_interval, timing, tune
from analysis.reconstruction import Dequeue
from analysis.replay import (
    Policy,
    Replay,
    Sampler,
    candidates,
    link_bytes,
    load_trace,
    replay,
)
from control.generate_p4_params import ROOT
from experiments.workload import SERVICE_PPS, TEST_SEEDS, TUNE_SEEDS, schedule


def point(i, depth, time, sample=None):
    return Dequeue(2, 2, i, time, depth, sample)


class WorkloadTests(unittest.TestCase):
    def test_splits_rates_and_packet_order(self):
        self.assertTrue(set(TUNE_SEEDS).isdisjoint(TEST_SEEDS))
        for seed in (*TUNE_SEEDS, *TEST_SEEDS):
            trains = list(schedule(seed))
            self.assertEqual(trains, list(schedule(seed)))
            self.assertEqual(len(trains), 8)
            offset = 1
            for train in trains:
                self.assertEqual(train.first_seq, offset)
                offset += train.count
                self.assertGreater(train.rate_pps, SERVICE_PPS)
                if train.kind.endswith("-miss"):
                    self.assertTrue(
                        any(
                            t.kind + "-miss" == train.kind
                            and t.rate_pps == train.rate_pps
                            and t.count > train.count
                            for t in trains
                        )
                    )


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/default.yaml").read_text())

    def test_each_link_pays_for_all_records_it_carries(self):
        self.assertEqual(link_bytes(False, False), 0)
        self.assertEqual(link_bytes(True, False), 40)
        self.assertEqual(link_bytes(False, True), 20)
        self.assertEqual(link_bytes(True, True), 52)

    def test_t1_cost_uses_plain_packets_and_removes_all_ptt_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "queue_trace.csv").write_text(
                "switch_id,egress_port,port_seq,egress_ts_us,qdepth,ipv4_bytes,ptt_bytes\n"
                "1,2,1,1,0,120,20\n1,2,2,2,0,200,0\n"
                "2,2,1,4,0,132,32\n2,2,2,5,20,200,0\n"
            )
            (root / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n1,2,2,4,0\n1,1,2,1,0\n"
            )
            trace = load_trace(root)
            self.assertEqual((trace.original_bytes, trace.measured_bytes), (600, 52))
            default = replay(trace, Policy("ptt", (2, 8)), self.cfg, verify=True)
            self.assertEqual(default.extra_bytes, [52, 0])
            self.assertEqual(default.points[1].sample, None)
            full = replay(trace, Policy("full"), self.cfg)
            self.assertEqual(full.extra_bytes, [52, 52])
            self.assertEqual(full.points[1].sample, 20)
            with self.assertRaisesRegex(ValueError, "received records"):
                replay(trace, Policy("full"), self.cfg, verify=True)

    def test_window_diagnostics_count_only_reports_before_crossing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "trains.csv").write_text("kind,first_seq,count,rate_pps\nfast,1,6,3000\n")
            (root / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n"
            )
            with (root / "queue_trace.csv").open("w") as stream:
                stream.write(
                    "switch_id,egress_port,port_seq,egress_ts_us,qdepth,ipv4_bytes,ptt_bytes\n"
                )
                for switch in (1, 2):
                    for i, q in enumerate([0, 40, 50, 60, 70, 96]):
                        stream.write(
                            f"{switch},2,{i + 1},{1 + i * 5000},{q if switch == 2 else 0},288,0\n"
                        )
            details = defaultdict(list)
            policy = Policy("fixed", (40, 96))
            (result,) = evaluate(root, 1, [policy], self.cfg, [50], "include", details=details)
            self.assertEqual(result.mae, 30)
            (event,) = details["events"]
            self.assertEqual(event["samples"], 2)
            self.assertEqual(event["watch_samples"], 1)
            self.assertEqual(event["burst_samples"], 0)
            self.assertEqual(event["elevated_lead_us"], 20000)
            self.assertEqual(event["elevated_sample_lead_us"], 5000)
            self.assertEqual(event["error_before_elevated_sample"], 150)
            self.assertEqual(event["burst_lead_us"], 0)

    def test_fixed_uses_the_same_epochs_sampling_phase_and_recovery(self):
        fixed = Sampler(Policy("fixed", (40, 80)), self.cfg)
        samples, states = [], []
        for i, (q, t) in enumerate(
            [(0, 1), (100, 2), (40, 5001), (80, 10001), (0, 15001), (0, 20001), (0, 25001)]
        ):
            samples.append(fixed.step(point(i + 1, q, t)))
            states.append(fixed.port.state)
        self.assertEqual(states, [0, 0, 1, 2, 2, 2, 1])
        self.assertEqual(samples, [True, False, False, True, True, True, False])

    def test_delta_uses_last_report_in_both_directions_and_freshness(self):
        policy = Sampler(Policy("delta", (3,)), self.cfg)
        values = [(0, 1), (2, 2), (3, 3), (1, 4), (0, 5), (1, 100005), (3, 100006)]
        self.assertEqual(
            [policy.step(point(i, q, t)) for i, (q, t) in enumerate(values)],
            [True, False, True, False, True, True, False],
        )

    def test_periodic_phase_and_immediate_reactive(self):
        periodic = Sampler(Policy("periodic", (3,)), self.cfg)
        reactive = Sampler(Policy("reactive"), self.cfg)
        points = [point(i, i + 94, i) for i in range(1, 5)]
        self.assertEqual([periodic.step(p) for p in points], [True, False, False, True])
        self.assertEqual([reactive.step(p) for p in points], [True, True, True, True])

    def test_one_config_per_setting(self):
        grid = list(candidates(self.cfg))
        self.assertEqual(len(grid), len(set(grid)))
        self.assertIn(Policy("ptt", (2, 8)), grid)
        self.assertIn(Policy("fixed", (96, 96)), grid)


class ComparisonTests(unittest.TestCase):
    def test_pairing_uses_seed_and_resamples_the_difference(self):
        a = Result(1, Policy("ptt", (2, 8)), 50, 1000, 9, 2, 2, 1.0, 2, None, None)
        b = a._replace(seed=2, mae=15)
        self.assertEqual(
            paired_interval([b._replace(mae=18), a._replace(mae=5)], [a, b]), (2, 3, 3, 3)
        )

    def test_tuning_cap_counts_runs_without_events_and_ignores_other_windows(self):
        short, long = Policy("ptt", (1, 2)), Policy("ptt", (2, 8))
        a = Result(1, short, 50, 1000, 7, 2, 2, 1.0, 2, None, None)
        b = a._replace(policy=long, extra_bytes=9, mae=1)
        rows = [
            a,
            b,
            b._replace(seed=2, extra_bytes=13, events=0, scored=0, mae=None),
            a._replace(seed=2, events=0, scored=0, mae=None),
            a._replace(window_ms=10, mae=0),
        ]
        self.assertEqual(tune(rows, 50, [0.5, 1.0, 1.2]), {(1.0, "ptt"): short, (1.2, "ptt"): long})

    def test_late_missing_and_retained_bursts_and_first_elevated_sample(self):
        queue = {"release_threshold_packets": 64, "event_threshold_packets": 96}
        depths = [35, 87, 96, 98, 63, 97, 62, 99]
        pts = [
            point(i + 1, q, i * 1000, q if i in (1, 3, 4, 5) else None)
            for i, q in enumerate(depths)
        ]
        run = Replay(pts, [], [1, 1, 1, 2, 2, 2, 0, 0])
        self.assertEqual(timing(run, 2, 1, queue), ("new", 2000, 1000, 2))
        self.assertEqual(timing(run, 2, 2, queue), ("new", -1000, -1000, 4))
        self.assertEqual(timing(run, 5, 2, queue), ("retained", None, None, None))
        self.assertEqual(timing(run, 7, 2, queue), ("absent", None, None, None))
