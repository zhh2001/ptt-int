import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import yaml

from analysis.budgets import sampler_config
from analysis.compare import write_csv
from analysis.model import Port, port_config
from analysis.online import MEASURES, contrasts, event_means, rate_shifts, score_trace
from analysis.reconstruction import Dequeue
from analysis.replay import Policy, Sampler, online_policy
from control.generate_p4_params import ROOT, parameters
from experiments.online import FAMILIES, RATES, SEEDS, TRAFFIC, deploy, schedule


class OnlineTests(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        self.depth = Policy("ratelevel", (56, 72, 6, 2, 8, "margin", "delay"))

    def test_balanced_adjacent_deployments(self):
        runs = list(schedule())
        self.assertEqual(runs, list(schedule()))
        self.assertEqual(len(runs), 64)
        seen = set()
        first = Counter()
        for a, b in zip(runs[::2], runs[1::2], strict=True):
            self.assertEqual((a["position"], b["position"]), (1, 2))
            self.assertEqual({a["family"], b["family"]}, set(FAMILIES))
            for key in ("pair", "workload", "service_pps", "seed"):
                self.assertEqual(a[key], b[key])
            w, r, s = a["workload"], a["service_pps"], a["seed"]
            seen.add((w, r, s))
            first[w, r, a["family"]] += 1
        self.assertEqual(
            seen, {(w, r, s) for w in SEEDS for r in RATES for s in SEEDS[w]}
        )
        for w in SEEDS:
            for r in RATES:
                for f in FAMILIES:
                    self.assertEqual(first[w, r, f], 4)
            a, b = (TRAFFIC[w](SEEDS[w][0], RATES[0]) for _ in range(2))
            self.assertEqual(a.trains, b.trains)
            self.assertEqual(a.arrivals, b.arrivals)

    def test_capture_timeout_reuses_plan_and_resume_skips_complete_run(self):
        plans = []

        def collect(folder, cfg, seed, pipeline, *, traffic, service_pps):
            folder.mkdir()
            plans.append(traffic.arrivals)
            if len(plans) == 1:
                raise subprocess.TimeoutExpired(["tcpdump"], 5)

        row = next(schedule())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_csv(root / "schedule.csv", [row])
            cell = root / row["workload"] / str(row["service_pps"]) / row["family"]
            cell.mkdir(parents=True)
            (cell / "config.yaml").write_text(yaml.safe_dump(self.cfg))
            with patch("experiments.online.collect", collect):
                deploy(root)
                deploy(root)
            self.assertEqual(len(plans), 2)
            self.assertEqual(plans[0], plans[1])
            self.assertTrue((cell / f"test-{row['seed']}" / "complete").is_file())

    def test_depth_validation_and_priority(self):
        self.assertNotIn("BURST_DEPTH", parameters(self.cfg))
        cfg = sampler_config(self.cfg, 2000, self.depth)
        params = parameters(cfg)
        self.assertEqual((params["WATCH_DEPTH"], params["BURST_DEPTH"]), (56, 72))
        self.assertEqual(
            (params["PORT_WATCH_DEPTH"], params["PORT_BURST_DEPTH"]), (16, 96)
        )
        with self.assertRaises(ValueError):
            parameters(dict(self.cfg, burst_depth=cfg["burst_depth"]))
        for packets, rule in [
            (55, "depth"),
            (97, "depth"),
            (72, "unknown"),
            (True, "delay"),
        ]:
            with self.assertRaises(ValueError):
                parameters(dict(cfg, burst_depth={"packets": packets, "rule": rule}))
        with self.assertRaisesRegex(ValueError, "must not exceed"):
            parameters(
                dict(
                    cfg,
                    watch_depth={"packets": 56, "rule": "delay"},
                    burst_depth={"packets": 72, "rule": "depth"},
                )
            )
        equal = dict(cfg, watch_depth=cfg["burst_depth"])
        parameters(equal)
        p = Port()
        p.step(0, 0, equal)
        p.step(72, 5000, equal)
        self.assertEqual(p.state, 2)

    def test_replay_matches_deployed_port_and_isolates_counterfactuals(self):
        cfg = sampler_config(self.cfg, 2000, self.depth)
        self.assertEqual(online_policy(cfg), self.depth)
        pred = Policy("gated", (4, 16, 6, 2, 8))
        self.assertEqual(
            sampler_config(cfg, 2000, pred), sampler_config(self.cfg, 2000, pred)
        )
        for port in ((1, 2), (2, 2)):
            local = port_config(cfg, *port)
            model = Port()
            sampler = Sampler(self.depth, cfg, port=port)
            counter = Sampler(pred, cfg, port=port)
            self.assertNotIn("watch_depth", counter.cfg)
            self.assertNotIn("burst_depth", counter.cfg)
            for i, q in enumerate((0, 15, 16, 55, 56, 71, 72, 95, 96, 16, 16, 16), 1):
                now = i * local["predictor"]["epoch_us"]
                expected = model.step(q, now, local)[0]
                self.assertEqual(
                    sampler.step(Dequeue(*port, i, now, q, None)), expected
                )
                self.assertEqual(sampler.port, model)

    def test_pattern_weighting(self):
        self.assertEqual(event_means({"a": [1, 3, 5], "b": [7]}), 5)

    def test_actual_and_counterfactual_on_the_same_crossing(self):
        configs = {
            "gated": sampler_config(self.cfg, 2000, Policy("gated", (4, 16, 3, 2, 8))),
            "ratelevel": sampler_config(self.cfg, 2000, self.depth),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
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
            (pred, depth), events = score_trace(root, configs, "ratelevel")
        # Only the predictive setting reports the 4-packet rise before crossing.
        self.assertEqual((pred["extra_bytes"], depth["extra_bytes"]), (92, 72))
        self.assertEqual((pred["mae50"], depth["mae50"]), (0, 2))
        self.assertEqual(len(events), 6)
        self.assertTrue(all(e["seq"] == 3 and e["points"] == 2 for e in events))

    def test_cross_replay_and_paired_rate_change(self):
        rows = []
        for seed in (1, 2):
            for rate, delta in zip(RATES, (0, 2), strict=True):
                for pos, deployed in enumerate(FAMILIES, 1):
                    for sampler in FAMILIES:
                        value = {
                            ("gated", "gated"): 1,
                            ("gated", "ratelevel"): 3,
                            ("ratelevel", "gated"): 6,
                            ("ratelevel", "ratelevel"): 5,
                        }[deployed, sampler]
                        if sampler == "ratelevel":
                            value += seed + delta
                        rows.append(
                            dict(
                                seed=seed,
                                workload="holds",
                                service_pps=rate,
                                deployed=deployed,
                                position=pos,
                                sampler=sampler,
                                events=pos,
                                packets=8,
                                **dict.fromkeys(MEASURES, value),
                            )
                        )
        pairs = list(contrasts(rows))
        self.assertEqual(pairs[0]["deployed_mae50"], 5)
        self.assertEqual(pairs[0]["fixed_mae50"], 1.5)
        self.assertEqual(pairs[0]["residual_mae50"], 3.5)
        for r in rate_shifts(pairs):
            expected = 0 if r["contrast"] == "residual" else 2
            self.assertEqual((r["difference"], r["lo95"], r["hi95"]), (expected,) * 3)
