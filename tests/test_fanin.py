import random
import unittest
from collections import Counter, defaultdict
from unittest.mock import Mock, patch

from analysis.calibration import CALIBRATION as OLD_CALIBRATION
from analysis.calibration import PAIRS, selections
from analysis.calibration import SEEDS as OLD_SEEDS
from analysis.fanin import SEGMENTS, contributions, plans
from analysis.floor import FAMILIES
from analysis.generalization import summarize
from analysis.replay import Policy
from experiments.fanin import (
    ACTIVE,
    CALIBRATION,
    DRAIN,
    FLOWS,
    GAP,
    KINDS,
    SEEDS,
    SPREAD,
    FanInTraffic,
    arrivals,
    flow_sizes,
    span,
)
from experiments.stress import Traffic
from experiments.transfer import RATES


class FanInTests(unittest.TestCase):
    def test_equal_traffic_and_paired_jitter(self):
        for total in (168, 188, 192):
            sizes = flow_sizes(total, random.Random(1))
            self.assertEqual(len(sizes), FLOWS)
            self.assertGreater(len(set(sizes)), 1)
            self.assertEqual(sum(sizes[:4]), total // 2)
            self.assertEqual(sum(sizes[4:]), total // 2)
            schedules = [arrivals(k, 211, 0, total) for k in KINDS]
            original = Counter(flow for t, flow in schedules[0])
            self.assertEqual(original[FLOWS], (ACTIVE + DRAIN) // 4)
            self.assertEqual(sum(original.values()), total + 93)
            background = [t for t, flow in schedules[0] if flow == FLOWS]
            self.assertEqual([int(t // 4) for t in background], list(range(93)))
            for points in schedules:
                self.assertEqual(Counter(flow for t, flow in points), original)
                self.assertEqual([t for t, flow in points if flow == FLOWS], background)
                self.assertTrue(all(t < ACTIVE for t, flow in points if flow != FLOWS))

    def test_flow_start_times_and_gap(self):
        for kind in KINDS:
            points = arrivals(kind, 212, 1, 192)
            start = []
            for flow in range(FLOWS):
                times = [t for t, j in points if j == flow]
                a, length = span(kind, flow)
                self.assertEqual(times[0], a)
                self.assertLess(times[-1], a + length)
                start.append(times[0])
            if kind == "together":
                self.assertEqual(start, [0] * 8)
            elif kind == "waves":
                self.assertEqual(start, [0] * 4 + [68] * 4)
                self.assertFalse(any(44 <= t < 44 + GAP and j != FLOWS for t, j in points))
            else:
                self.assertEqual(start, [i * SPREAD / 7 for i in range(8)])

    def test_cross_rate_pairing_and_separate_seeds(self):
        self.assertTrue(set(SEEDS + CALIBRATION).isdisjoint(OLD_CALIBRATION + OLD_SEEDS))
        self.assertTrue(set(SEEDS).isdisjoint(CALIBRATION))
        for seed in SEEDS + CALIBRATION:
            a, b = FanInTraffic(seed, 500), FanInTraffic(seed, 2000)
            self.assertEqual(a.arrivals, sorted(a.arrivals))
            self.assertEqual([(t / 4, f) for t, f in a.arrivals], b.arrivals)
            slots = defaultdict(list)
            for train in a.trains:
                slots[train.slot].append(train)
                self.assertEqual(train.slot < 4, train.target >= 96)
            self.assertEqual(len(slots), 6)
            for group in slots.values():
                self.assertCountEqual([t.kind for t in group], KINDS)
                self.assertEqual(len({(t.count, t.target) for t in group}), 1)

    def test_socket_dispatch_supports_existing_boolean_ids(self):
        traffic = object.__new__(Traffic)
        traffic.arrivals = [(0, False), (0, True), (0, 8)]
        sockets = [Mock() for _ in range(9)]
        dst = ("127.0.0.1", 9000)
        traffic.send(sockets, dst)
        for seq, i in enumerate((0, 1, 8), 1):
            sockets[i].sendto.assert_called_once_with(seq.to_bytes(4, "big") + bytes(256), dst)

    def test_calibration_clips_to_common_cost_range(self):
        for lo, hi, target in ((0.8, 1.1, 1.0), (1.05, 1.2, 1.05), (0.7, 0.98, 0.98)):
            costs = {Policy(f, (i,)): v for f in FAMILIES for i, v in enumerate((lo, hi))}
            selected = list(selections(costs, nearest=True))
            self.assertEqual({r["plan"] for r in selected}, {"matched"})
            self.assertEqual({r["target_pct"] for r in selected}, {target})
        costs[Policy("gated", (0,))] = 1.1
        costs[Policy("gated", (1,))] = 1.2
        with self.assertRaisesRegex(ValueError, "no common"):
            list(selections(costs, nearest=True))

    def test_transfer_keeps_original_matched_weights(self):
        def source(root, cfg, filename):
            weight = 0.2 if filename == "transfer.csv" else 0.7
            return {
                r: {
                    (plan, family): {Policy(family, (0,)): p, Policy(family, (1,)): 1 - p}
                    for family in FAMILIES
                    for plan, p in (("matched", weight), ("low", 0.5))
                }
                for r in RATES
            }

        with patch("analysis.fanin.load_plans", side_effect=source):
            selected = plans(None, None)
        for rate in RATES:
            for family in FAMILIES:
                policy = Policy(family, (0,))
                self.assertEqual(selected[rate]["transfer", family][policy], 0.2)
                self.assertEqual(selected[rate]["local", family][policy], 0.7)

    def test_three_pattern_mean_and_time_split(self):
        rows = []
        for seed in SEEDS:
            for i, family in enumerate(FAMILIES):
                for j, kind in enumerate(KINDS):
                    v = i * (j + 1)
                    rows.append(
                        {
                            "service_pps": "all",
                            "plan": "transfer",
                            "family": family,
                            "seed": seed,
                            "kind": kind,
                            "events": 4,
                            "cost": 1,
                            "mae50": 6 * v,
                            "first25": 3 * v,
                            "next15": 2 * v,
                            "last10": v,
                        }
                    )
        tables = summarize(rows, seeds=SEEDS, pairs=PAIRS, kinds=KINDS, reference=None)
        self.assertNotIn("shifts", tables)
        self.assertEqual(tables["summary"][1]["mae50"], 12)
        self.assertEqual(tables["summary"][1]["worst"], 18)
        parts = list(contributions(rows))
        for r in tables["differences"]:
            if r["kind"] == "worst":
                continue
            group = [s for s in parts if s["kind"] == r["kind"] and s["first"] == r["first"]]
            self.assertCountEqual([s["segment"] for s in group], SEGMENTS)
            self.assertEqual(sum(s["difference"] for s in group), r["difference"])
