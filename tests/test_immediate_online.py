import csv
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import yaml

from analysis.budgets import sampler_config
from analysis.immediate_online import (
    first_pass_check,
    reference_settings,
    sharing_pairs,
)
from analysis.model import Port, port_config
from analysis.online import contrasts, score_trace
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Sampler, online_policy
from control.generate_p4_params import ROOT, parameters
from experiments.immediate import FAMILIES, RATES, SEEDS, freeze
from experiments.refined import SEEDS as PREVIOUS


def policies(quiet):
    return (
        Policy("prompt", (1, 2, quiet, 2, 8)),
        Policy("instant", (64, 80, quiet, 2, 8, "margin", "depth")),
    )


class ImmediateOnlineTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())

    def test_round_trip_and_register_model_match_frozen_replay(self):
        for policy in policies(6):
            for rate in RATES:
                cfg = sampler_config(self.cfg, rate, policy)
                self.assertEqual(online_policy(cfg), policy)
                macros = parameters(cfg)
                self.assertEqual("PER_DEPARTURE_DEPTH" in macros, policy.name == "instant")
                self.assertEqual("IMMEDIATE_RECOVERY" in macros, policy.name == "prompt")
                for port in ((1, 2), (2, 2)):
                    model = Port()
                    local = port_config(cfg, *port)
                    sampler = Sampler(policy, cfg, port=port)
                    for i, q in enumerate((80, 79, 63, 32, 35, 96, 77, 67, 65, 3, 2, 98, 0)):
                        t = (i // 2) * 5000 if i < 11 else i * 100000
                        sent = model.step(q, t, local)[0]
                        self.assertEqual(sent, sampler.step(Dequeue(*port, i + 1, t, q, None)))
                        self.assertEqual(model.state, sampler.port.state)

    def test_options_reject_incompatible_triggers(self):
        pred, depth = [sampler_config(self.cfg, 1000, p) for p in policies(6)]
        for cfg, bad in (
            (pred, {"immediate_recovery": 1}),
            (depth, {"per_departure": "true"}),
            (pred, {"fast_watch": True}),
            (depth, {"watch_at_release": True}),
            (pred, {"immediate_recovery": False, "per_departure": True}),
            (depth, {"per_departure": False, "immediate_recovery": True}),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parameters({**cfg, "change": cfg["change"] | bad})

    def test_freeze_deploys_only_the_joint_setting_and_balances_pairs(self):
        with tempfile.TemporaryDirectory() as folder, patch(
            "experiments.online.build"
        ) as build:
            source = Path(folder)
            dest = source / "runs"
            dest.mkdir()
            for w in SEEDS:
                (source / w).mkdir()
                with (source / w / "plans.csv").open("w", newline="") as stream:
                    out = csv.writer(stream)
                    out.writerow(["service_pps", "plan", "family", "policy", "probability"])
                    for rate in RATES:
                        for share, quiet in ((0, 3), (50, 6), (100, 8)):
                            for policy in policies(quiet):
                                out.writerow(
                                    [rate, f"single-{share}", policy.name, policy.label, 1]
                                )
            freeze(source, dest)
            self.assertEqual(build.call_count, 18)
            with (dest / "policies.csv").open() as stream:
                self.assertEqual(
                    {r["policy"] for r in csv.DictReader(stream)},
                    {p.label for p in policies(6)},
                )
            for refs in reference_settings(dest).values():
                for family in FAMILIES:
                    for ms, quiet in ((50, 3), (10, 8)):
                        self.assertEqual(refs[family, ms]["change"]["quiet_packets"], quiet)
            with (dest / "schedule.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 144)
            first = Counter()
            for a, b in zip(rows[::2], rows[1::2], strict=True):
                self.assertEqual((a["position"], b["position"]), ("1", "2"))
                self.assertEqual({a["family"], b["family"]}, set(FAMILIES))
                for k in ("pair", "seed", "workload", "service_pps"):
                    self.assertEqual(a[k], b[k])
                self.assertNotIn(int(a["seed"]), PREVIOUS[a["workload"]])
                first[a["workload"], a["service_pps"], a["family"]] += 1
            self.assertEqual(len(first), 18)
            self.assertEqual(set(first.values()), {4})

    def test_specialists_replay_their_own_records_on_both_traces(self):
        cfg = {p.name: sampler_config(self.cfg, 1000, p) for p in policies(6)}
        refs = {
            (p.name, ms): sampler_config(self.cfg, 1000, p)
            for ms, quiet in ((50, 3), (10, 8))
            for p in policies(quiet)
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "trains.csv").write_text("kind,count\ncontinuous,3\n")
            (root / "queue_trace.csv").write_text(
                "switch_id,egress_port,port_seq,egress_ts_us,qdepth,ipv4_bytes,ptt_bytes\n"
                "1,2,1,0,0,308,20\n1,2,2,100,0,288,0\n1,2,3,200,0,288,0\n"
                "2,2,1,0,0,320,32\n2,2,2,500,4,288,0\n2,2,3,500,96,308,20\n"
            )
            (root / "telemetry.csv").write_text(
                "packet_num,switch_id,egress_port,hop_ts_low_us,qdepth\n"
                "1,1,2,0,0\n1,2,2,0,0\n3,2,2,500,96\n"
            )
            all_rows = []
            for i, family in enumerate(FAMILIES):
                rows, _ = score_trace(
                    root,
                    cfg,
                    family,
                    specialists=refs,
                    position=i + 1,
                    seed=351,
                    workload="holds",
                    service_pps=1000,
                )
                for r in rows:
                    self.assertEqual(
                        (r["mae50"], r["specialist50"], r["specialist10"]), (2, 0, 2)
                    )
                    self.assertGreater(r["specialist_cost50"], r["specialist_cost10"])
                    r["joint"] = (r["mae50"] + r["mae10"]) / 2
                    r["separate"] = (r["specialist50"] + r["specialist10"]) / 2
                    r["extra"] = r["joint"] - r["separate"]
                all_rows.extend(rows)
        # Different errors on the two recorded trajectories must receive equal weight.
        all_rows[1]["joint"] += 4
        all_rows[1]["extra"] += 4
        a = next(contrasts(all_rows, ("joint",), families=FAMILIES))
        b = next(sharing_pairs(all_rows))
        self.assertEqual((a["fixed_joint"], a["deployed_joint"]), (2, 0))
        self.assertEqual(b["separate"] + b["extra"], a["fixed_joint"])
        with self.assertRaises(ValueError):
            list(sharing_pairs(all_rows[:-1]))

    def test_first_pass_summary_keeps_cell_weights_when_pair_counts_vary(self):
        rows = [
            {
                "workload": "holds",
                "service_pps": rate,
                "seed": seed,
                "prompt_retries": 0,
                "instant_retries": int(rate == 500 and seed == 2),
                "deployed_joint": value,
                "fixed_joint": value,
                "deployed_cost": 0,
                "fixed_cost": 0,
            }
            for rate, value in ((500, 3), (1000, 0), (2000, 0))
            for seed in (1, 2)
        ]
        result = next(r for r in first_pass_check(rows) if r["workload"] == "all")
        self.assertEqual(result["pairs"], 5)
        self.assertEqual((result["difference"], result["lo95"], result["hi95"]), (1, 1, 1))
        rows[0]["prompt_retries"] = 1
        with self.assertRaisesRegex(ValueError, "no first-pass pair"):
            list(first_pass_check(rows))
