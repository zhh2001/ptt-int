import csv
import tempfile
import unittest
from pathlib import Path

from analysis.reconstruction import (
    Dequeue,
    Metrics,
    analyze,
    mark_crossings,
    measure_events,
    read_t1,
    reconstruction_errors,
    score,
    summarize,
)

QUEUE = {
    "event_threshold_packets": 96,
    "release_threshold_packets": 64,
    "capacity_packets": 128,
}


class CrossingTests(unittest.TestCase):
    def test_release_is_strict_and_each_port_rearms_independently(self):
        points = [
            Dequeue(1, 2, 1, 10, 95, 95),
            Dequeue(1, 2, 2, 11, 96, None),
            Dequeue(1, 3, 1, 11, 100, None),
            Dequeue(2, 2, 1, 1, 99, None),
            Dequeue(1, 2, 3, 12, 64, None),
            Dequeue(1, 2, 4, 13, 98, 98),
            Dequeue(1, 2, 5, 14, 63, None),
            Dequeue(1, 3, 2, 14, 97, 97),
            Dequeue(1, 2, 6, 15, 97, None),
        ]
        events = [p for p, crossing in mark_crossings(points, QUEUE) if crossing]
        self.assertEqual(events, [points[i] for i in (1, 2, 3, 8)])

    def test_only_the_latest_report_from_the_same_port_can_supply_an_estimate(self):
        points = [
            Dequeue(1, 2, 1, 7, 0, 0),
            Dequeue(2, 2, 1, 5, 11, None),
            Dequeue(1, 3, 1, 8, 41, 41),
            Dequeue(1, 2, 2, 8, 23, None),
            Dequeue(1, 2, 3, 8, 38, 38),
            Dequeue(1, 2, 4, 9, 18, None),
        ]
        errors = [error for _, _, error in reconstruction_errors(points, QUEUE)]
        self.assertEqual(errors, [0, None, 0, 23, 0, 20])


class MetricTests(unittest.TestCase):
    def test_left_edge_prior_estimate_and_same_microsecond_order(self):
        points = [
            Dequeue(1, 2, 1, 999, 5, 5),
            Dequeue(1, 2, 2, 1000, 9, None),
            Dequeue(1, 2, 3, 2000, 17, None),
            Dequeue(2, 2, 1, 2001, 45, 45),
            Dequeue(1, 2, 4, 3000, 45, None),
            Dequeue(1, 2, 5, 3000, 96, 96),
            Dequeue(1, 2, 6, 3000, 100, 100),
        ]
        strict = list(measure_events(points, QUEUE, [2, 1], include_same_us=False))
        self.assertEqual(
            strict,
            [
                (points[5], 2, Metrics(2, 2, 1, 8, 8 / 128)),
                (points[5], 1, Metrics(1, 1, 1, 12, 12 / 128)),
            ],
        )
        ordered = list(measure_events(points, QUEUE, [1], include_same_us=True))
        self.assertEqual(ordered, [(points[5], 1, Metrics(2, 2, 1, 26, 26 / 128))])

    def test_first_report_at_crossing_cannot_backfill_the_window(self):
        points = [
            Dequeue(1, 2, 1, (1 << 48) - 500, 35, None),
            Dequeue(1, 2, 2, 500, 99, 99),
            Dequeue(1, 2, 3, 1500, 60, None),
            Dequeue(1, 2, 4, 2500, 101, None),
        ]
        rows = list(measure_events(points, QUEUE, [1], include_same_us=True))
        self.assertEqual(
            rows,
            [
                (points[1], 1, Metrics(1, 0, 0, None, None)),
                (points[3], 1, Metrics(1, 1, 1, 39, 39 / 128)),
            ],
        )

    def test_empty_uncovered_and_perfect_windows_are_distinct(self):
        self.assertEqual(score([], 128), Metrics(0, 0, None, None, None))
        self.assertEqual(score([None], 128), Metrics(1, 0, 0, None, None))
        self.assertEqual(score([0], 128), Metrics(1, 1, 1, 0, 0))
        self.assertEqual(score([None, 0, 10, 5], 100), Metrics(4, 3, 0.75, 5, 0.05))

    def test_equal_event_weight_and_point_coverage(self):
        events = [score(errors, 128) for errors in ([8], [0, 0, 0], [None], [])]
        self.assertEqual(summarize(events), (2, Metrics(5, 4, 0.8, 4, 4 / 128)))
        self.assertEqual(summarize([]), (0, Metrics(0, 0, None, None, None)))


class T1InputTests(unittest.TestCase):
    def test_analysis_preserves_empty_windows_and_runs_without_crossings(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "queue_trace.csv").write_text(
                "switch_id,egress_port,port_seq,egress_ts_us,qdepth\n"
                "1,2,1,1,20\n1,2,2,2001,34\n1,2,3,4001,96\n"
            )
            (run / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n1,1,2,1,20\n"
            )
            analyze(run, QUEUE, [1, 2], "include")
            with (run / "reconstruction_events.csv").open() as stream:
                short, long = csv.DictReader(stream)
            self.assertEqual((short["points"], short["mae_packets"]), ("0", ""))
            self.assertEqual((long["event_seq"], long["mae_packets"]), ("3", "14.0"))
            with (run / "reconstruction_summary.csv").open() as stream:
                short, long = csv.DictReader(stream)
            self.assertEqual((short["events"], short["scored_events"]), ("1", "0"))
            self.assertEqual((long["scored_events"], long["coverage"]), ("1", "1.0"))

            analyze(run, dict(QUEUE, event_threshold_packets=97), [2], "include")
            with (run / "reconstruction_summary.csv").open() as stream:
                (summary,) = csv.DictReader(stream)
            self.assertEqual((summary["events"], summary["mae_packets"]), ("0", ""))

    def test_only_received_hops_supply_samples(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "queue_trace.csv").write_text(
                "switch_id,egress_port,port_seq,egress_ts_us,qdepth,inserted\n"
                "1,2,1,4294967295,4,1\n"
                "1,2,2,4294967296,9,1\n"
                "1,2,3,4294967296,12,1\n"
                "2,2,1,33,0,1\n"
            )
            (run / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n"
                "1,2,2,33,0\n"
                "1,1,2,4294967295,4\n"
                "3,1,2,0,12\n"
            )
            self.assertEqual(
                list(read_t1(run)),
                [
                    Dequeue(1, 2, 1, 4294967295, 4, 4),
                    Dequeue(1, 2, 2, 4294967296, 9, None),
                    Dequeue(1, 2, 3, 4294967296, 12, 12),
                    Dequeue(2, 2, 1, 33, 0, 0),
                ],
            )

    def test_different_switch_time_cannot_be_joined_by_packet_number_alone(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "queue_trace.csv").write_text(
                "switch_id,egress_port,port_seq,egress_ts_us,qdepth\n1,2,1,8,7\n"
            )
            (run / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n1,1,2,9,7\n"
            )
            with self.assertRaisesRegex(ValueError, "timestamp mismatch"):
                list(read_t1(run))
