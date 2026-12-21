import csv
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from analysis.baselines import WORKLOADS
from analysis.joint import SEEDS as PREVIOUS
from analysis.online import analyze, high_rate_check
from experiments.online import FAMILIES, schedule
from experiments.refined import RATES, SEEDS, TRAFFIC


class RefinedTests(unittest.TestCase):
    def test_adjacent_pairs_and_new_seeds_in_all_nine_conditions(self):
        runs = list(schedule(SEEDS, RATES))
        self.assertEqual(len(runs), 144)
        self.assertEqual(runs, list(schedule(SEEDS, RATES)))
        first = Counter()
        cells = set()
        for left, right in zip(runs[::2], runs[1::2], strict=True):
            self.assertEqual((left["position"], right["position"]), (1, 2))
            self.assertEqual({left["family"], right["family"]}, set(FAMILIES))
            for field in ("pair", "workload", "service_pps", "seed"):
                self.assertEqual(left[field], right[field])
            w, rate, seed = left["workload"], left["service_pps"], left["seed"]
            cells.add((w, rate, seed))
            first[w, rate, left["family"]] += 1
        self.assertEqual(cells, {(w, r, s) for w in TRAFFIC for r in RATES for s in SEEDS[w]})
        for w in TRAFFIC:
            self.assertTrue(set(SEEDS[w]).isdisjoint((*WORKLOADS[w][0], *PREVIOUS[w])))
            for rate in RATES:
                for family in FAMILIES:
                    self.assertEqual(first[w, rate, family], 4)

    def test_queries_share_a_history_and_rates_stay_together_in_bootstrap(self):
        # The rate-specific offsets cancel within a seed. Independent draws for
        # each rate would give a nonzero interval width.
        runs = []
        offsets = {"fanin": 0, "holds": -1, "batches": 1}
        for name, delta in offsets.items():
            for seed in (1, 2):
                for rate, shift in zip(RATES, (-1, 0, 1), strict=True):
                    for pos, active in enumerate(FAMILIES, 1):
                        meta = dict(
                            workload=name,
                            service_pps=rate,
                            seed=seed,
                            deployed=active,
                            position=pos,
                            packets=128,
                            events=pos + 1,
                            mae25=9,
                            cost=1,
                        )
                        error = 3 + seed * shift
                        rows = [
                            dict(**meta, sampler="gated", mae50=0, mae10=2),
                            dict(
                                **meta,
                                sampler="ratelevel",
                                mae50=error + delta,
                                mae10=error + 2
                            ),
                        ]
                        runs.append((rows, []))
        with tempfile.TemporaryDirectory() as tmp, patch(
            "analysis.online.collect", return_value=runs
        ), patch("analysis.online.REFINED_SEEDS", dict.fromkeys(TRAFFIC, (1, 2))):
            root = Path(tmp)
            (root / "fanin/500/gated/failed-0-test-1").mkdir(parents=True)
            analyze(root, root, refined=True)
            with (root / "pairs.csv").open() as stream:
                pair = next(csv.DictReader(stream))
            self.assertEqual((pair["gated_retries"], pair["ratelevel_retries"]), ("1", "0"))
            with (root / "summary.csv").open() as stream:
                row = next(
                    r
                    for r in csv.DictReader(stream)
                    if r["workload"] == "fanin"
                    and r["service_pps"] == "all"
                    and r["metric"] == "joint"
                    and r["contrast"] == "deployed"
                )
            self.assertEqual((row["gated_events"], row["ratelevel_events"]), ("12", "18"))
            self.assertEqual(
                [
                    float(row[k])
                    for k in (
                        "gated_deployed",
                        "ratelevel_deployed",
                        "difference",
                        "lo95",
                        "hi95",
                    )
                ],
                [1, 4, 3, 3, 3],
            )
            with (root / "workloads.csv").open() as stream:
                gaps = list(csv.DictReader(stream))
            self.assertEqual([r["contrast"] for r in gaps], ["deployed", "fixed"])
            for gap in gaps:
                self.assertEqual(
                    [float(gap[k]) for k in ("difference", "lo95", "hi95")], [0.75] * 3
                )
            runs.pop()
            with self.assertRaises(ValueError):
                analyze(root, root, refined=True)

    def test_high_rate_check_conditions_on_both_runs_and_keeps_empty_cells(self):
        def pair(workload, rate, first, second, gap):
            return dict(
                workload=workload,
                service_pps=rate,
                gated_retries=first,
                ratelevel_retries=second,
                deployed_joint=gap,
                fixed_joint=gap / 2,
                deployed_cost=0,
                fixed_cost=0,
            )

        pairs = [
            pair("holds", 2000, 0, 0, 2),
            pair("holds", 2000, 0, 1, 5),
            pair("holds", 2000, 1, 0, 8),
            pair("holds", 500, 0, 0, 4),
            pair("fanin", 2000, 1, 1, 3),
        ]
        rows = {
            (r["workload"], r["contrast"]): r
            for r in high_rate_check(pairs)
            if r["metric"] == "joint"
        }
        self.assertEqual(rows["holds", "deployed"]["pairs"], 1)
        self.assertEqual(rows["holds", "deployed"]["difference"], 2)
        self.assertEqual(rows["holds", "fixed"]["difference"], 1)
        self.assertIsNone(rows["holds", "fixed"]["lo95"])
        self.assertEqual(rows["fanin", "fixed"]["pairs"], 0)
        self.assertIsNone(rows["fanin", "deployed"]["difference"])
