import unittest
from pathlib import Path

import yaml

from analysis.diagnosis import breakdown, event_metrics, swapped_sampler
from analysis.reconstruction import CLOCK_MASK, Dequeue
from analysis.replay import Policy, Replay, link_bytes


def point(seq, time, depth=1, sample=None):
    return Dequeue(2, 2, seq, time & CLOCK_MASK, depth, sample)


class DiagnosisTests(unittest.TestCase):
    def test_windows_and_state_samples(self):
        points = [point(i + 1, -60000) for i in range(46)]
        for age in (50000, 25000, 10000, 0):
            points.append(point(len(points) + 1, -age, sample=0))
        points.append(point(51, 0, 96, 96))
        run = Replay(points, [], [0] * 47 + [1, 2, 2, 2])
        errors = [2] * 46 + [1, 3, 5, 7, 100]
        metrics = event_metrics(run, errors, 47, 50)
        self.assertEqual(metrics["points"], 4)
        self.assertEqual(metrics["tail_points"], 1)
        self.assertEqual(metrics["tail_error"], 0.25)
        self.assertEqual(metrics["first25"], 0.25)
        self.assertEqual(metrics["next15"], 0.75)
        self.assertEqual(metrics["last10"], 3)
        self.assertEqual(metrics["mae50"], 4)
        self.assertEqual(metrics["mae50pkt"], 108 / 50)
        self.assertEqual(metrics["quiet_samples"], 1)
        self.assertEqual(metrics["watch_samples"], 1)
        self.assertEqual(metrics["burst_samples"], 2)
        self.assertEqual(metrics["burst_error"], 3)
        with self.assertRaisesRegex(ValueError, "50 prior"):
            event_metrics(run, errors, 0, 49)

    def test_shared_shim_and_tail_charged_to_original_episode(self):
        points = [point(i + 1, i * 1000, sample=1) for i in range(56)]
        points[54] = point(55, 54000, 96, 96)
        trains = [
            {"kind": "batch2", "first_seq": 1, "count": 50},
            {"kind": "batch2", "first_seq": 51, "count": 6},
        ]
        costs = [link_bytes(False, True)] * 56
        costs[52] = link_bytes(True, True)
        run = Replay(points, costs, [0] * 56)
        m = breakdown(
            run, trains, {"event_threshold_packets": 96, "release_threshold_packets": 64}, 100
        )["batch2"]
        self.assertEqual(m["upstream"], 40)
        self.assertEqual(m["before"], 72)
        self.assertEqual(m["miss"], 1000)
        self.assertEqual(m["other"], 40)
        self.assertEqual(m["cost"], sum(costs))
        self.assertEqual(m["tail_points"], 46)
        self.assertEqual(m["points"], 50)

    def setUp(self):
        self.cfg = yaml.safe_load(Path("config/change.yaml").read_text())
        self.a = Policy("gated", (1, 16, 6, 2, 8))
        self.b = Policy("ratelevel", (52, 96, 8, 2, 8, "margin", "depth"))

    def test_watch_swap_retains_burst_priority_and_rate_scaling(self):
        for port, depth, far in (((2, 2), 8, 32), ((1, 2), 52, 16)):
            a = swapped_sampler(self.cfg, 2000, port, self.a, self.b, "watch")
            b = swapped_sampler(self.cfg, 2000, port, self.b, self.a, "watch")
            self.assertEqual(a.fixed, (depth, None))
            self.assertEqual(b.fixed, (None, 96))
            self.assertEqual(b.cfg["predictor"]["far_horizon"], far)
            self.assertEqual(b.cfg["change"]["quiet_packets"], 8)
            self.assertEqual(a.cfg["change"]["quiet_packets"], 6)
            for sampler in (a, b):
                sampler.step(point(1, 0, 0))
                sampler.step(point(2, 5000, 80))
            self.assertEqual(a.port.state, 2)
            self.assertEqual(b.port.state, 1)
            b.step(point(3, 10000, 96))
            self.assertEqual(b.port.state, 2)

    def test_quiet_swap_preserves_trigger_and_other_limits(self):
        a = swapped_sampler(self.cfg, 2000, (2, 2), self.a, self.b, "quiet")
        b = swapped_sampler(self.cfg, 2000, (2, 2), self.b, self.a, "quiet")
        self.assertIsNone(a.fixed)
        self.assertEqual(b.fixed, (8, 96))
        for sampler, limit in ((a, 8), (b, 6)):
            self.assertEqual(
                sampler.cfg["change"],
                {"quiet_packets": limit, "watch_packets": 2, "low_fall_packets": 8},
            )
