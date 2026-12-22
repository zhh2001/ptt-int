import unittest

from analysis.crossing_visibility import alarms, describe, match_events
from analysis.reconstruction import CLOCK_MASK, Dequeue

QUEUE = {"event_threshold_packets": 96, "release_threshold_packets": 64}


def trace(depths, reported):
    return [
        Dequeue(2, 2, i, i * 100, q, q if i in reported else None)
        for i, q in enumerate(depths, 1)
    ]


class VisibilityTests(unittest.TestCase):
    def test_receiver_must_observe_release_before_another_alarm(self):
        points = trace([96, 63, 99, 64, 96, 62, 97], {1, 3, 4, 5, 6, 7})
        self.assertEqual([p.port_seq for p in alarms(points, QUEUE)], [1, 7])
        events = list(match_events(points, QUEUE))
        self.assertEqual([e["outcome"] for e in events], ["immediate", "missed", "immediate"])
        self.assertIsNone(describe(events)["max_delay_us"])

    def test_previous_miss_does_not_consume_the_next_alarm(self):
        points = trace([95, 96, 63, 96, 95, 97, 62, 96], {1, 3, 5, 6})
        events = list(match_events(points, QUEUE))
        self.assertEqual([e["outcome"] for e in events], ["missed", "late", "missed"])
        self.assertEqual((events[1]["lag_packets"], events[1]["delay_us"]), (2, 200))
        self.assertEqual(describe(events)["p95_lag_packets"], 2)

    def test_delayed_report_uses_departure_order_and_modular_clock(self):
        points = trace([96, 97, 63, 96, 97], {2, 3, 5})
        points[0] = points[0]._replace(egress_ts_us=200)
        points[3] = points[3]._replace(egress_ts_us=CLOCK_MASK - 9)
        events = list(match_events(points, QUEUE))
        self.assertEqual([e["delay_us"] for e in events], [0, 510])
        self.assertEqual(describe(events)["late"], 2)
        self.assertEqual(describe(events)["mean_delay_us"], 255)

    def test_extra_alarm_is_not_matched_to_a_future_crossing(self):
        points = trace([55, 50], {1, 2})
        points[0] = points[0]._replace(sample=96)
        result = describe(list(match_events(points, QUEUE)))
        self.assertEqual(result["extra"], 1)
        self.assertEqual(result["crossings"], 0)
        self.assertIsNone(result["coverage_pct"])
