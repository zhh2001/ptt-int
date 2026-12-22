"""Packet-by-packet checks on the actual compiled P4 control."""
import copy
import ipaddress
import json
import random
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import yaml
from bmv2_runtime import Switch
from scapy.all import IP, UDP, Ether, Raw
from scapy.utils import checksum

from analysis.model import CLOCK_MASK, Port, port_config
from collector.ptt_headers import PTTHop, PTTShim, decode_ptt
from control.generate_p4_params import ROOT, generate
from experiments.queue_trace import read_queue_log

MACS = {"src": "02:00:00:00:00:01", "dst": "02:00:00:00:00:02"}


def packet(q=0, now=1, payload=b"application payload"*4, hops=None, **ip_fields):
    fields = {
        "src": str(ipaddress.IPv4Address(q)),
        "dst": str(ipaddress.IPv4Address(now & 0xFFFFFFFF)),
        "id": now >> 32,
        "ttl": 64,
    }
    fields.update(ip_fields)
    dport = 9999
    if hops is not None:
        payload = bytes(PTTShim(hop_count=len(hops), hops=hops, original_udp_dport=9999)) + payload
        dport = 32768
    return Ether(**MACS) / IP(**fields) / UDP(sport=12345, dport=dport) / Raw(payload)


def compile_adapter(output, config, *flags):
    generate(config, Path(output) / "generated_params.p4")
    dest = Path(output) / "deterministic.json"
    subprocess.run(["p4c-bm2-ss", "--std", "p4-16", *flags, "-I", str(output), "-I", str(ROOT/"p4src"),
                    "-o", str(dest), str(ROOT/"tests/p4/deterministic.p4")],
                   check=True, capture_output=True, text=True)
    return dest


class ConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = yaml.safe_load((ROOT/"config/default.yaml").read_text())
        cls.tmp = tempfile.TemporaryDirectory(prefix="ptt-compile-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.binary = compile_adapter(cls.tmp.name, ROOT/"config/default.yaml")
        cls.sw = Switch(cls.binary)
        cls.addClassCleanup(cls.sw.close)

    def setUp(self):
        self.sw.reset()
        self.model = Port()

    def assert_registers(self, model=None, port=1):
        for name, value in (model or self.model).registers().items():
            self.assertEqual(self.sw.read(name, port), value, (name, port))

    def step(self, q, now, model=None, port=1, hops=None, payload=b"PTT payload"*10):
        model = model or self.model
        can_insert = hops is None or len(hops) < self.cfg["packet"]["max_hops"]
        emit, reason, far = model.step(q, now, port_config(self.cfg, 1, port), can_insert)
        source = packet(q, now, payload=payload, hops=hops)
        self.sw.forward(port)
        eport, raw = self.sw.exchange(source)
        self.assertEqual(eport, port)
        output = Ether(raw)
        ip, udp = output[IP], output[UDP]
        self.assertEqual(ip.ttl, 63)
        self.assertEqual(checksum(raw[14:14+ip.ihl*4]), 0)
        old_count = 0 if hops is None else len(hops)
        inserted = emit and can_insert
        added = (20 if hops is None else 12) if inserted else 0
        self.assertEqual(len(raw), len(bytes(source)) + added)
        self.assertEqual(ip.len, len(raw)-14)
        self.assertEqual(udp.len, ip.len-ip.ihl*4)
        if hops is not None or inserted:
            shim, records, app = decode_ptt(bytes(udp.payload))
            self.assertEqual(shim.hop_count, old_count + int(inserted))
            self.assertEqual(shim.original_udp_dport, 9999)
            self.assertEqual(app, payload)
            if inserted:
                hop = records[0]
                self.assertEqual((hop.switch_id, hop.egress_port, hop.state, hop.reason),
                                 (1, port, model.state, reason))
                self.assertEqual((hop.qdepth, hop.q_pred_far, hop.timestamp_low),
                                 (q, far, now & 0xFFFFFFFF))
                self.assertEqual(udp.chksum, 0)
            if hops is not None:
                self.assertEqual([bytes(h) for h in records[int(inserted):]], [bytes(h) for h in hops])
            self.assertEqual(bool(shim.flags & 1), emit and not can_insert)
        else:
            self.assertEqual(udp.dport, 9999)
            self.assertEqual(bytes(udp.payload), payload)
        self.assert_registers(model, port)
        return inserted, reason, output

    def seed(self, **values):
        self.model = Port(**values)
        for name, value in self.model.registers().items():
            self.sw.write(name, value)

    def test_register_inventory_matches_table_3(self):
        data = json.loads(self.binary.read_text())
        regs = {r["name"].split(".")[-1]:(r["bitwidth"], r["size"]) for r in data["register_arrays"]}
        expected = {"prev_q_reg":(32,512), "trend_q8_reg":(32,512), "last_epoch_reg":(48,512),
                    "state_reg":(2,512), "recovery_count_reg":(8,512), "sample_counter_reg":(32,512),
                    "last_report_reg":(48,512), "initialized_reg":(1,512), "switch_id_reg":(12,1)}
        self.assertEqual(regs, expected)
        self.assertEqual(sum(w for n,(w,s) in regs.items() if s == 512), 203)

    def test_first_packet_and_quiet_sampling_phase(self):
        selected = [i for i in range(65) if self.step(0, i+1)[0]]
        self.assertEqual(selected, [0, 32, 64])

    def test_known_growth_watch_burst_and_recovery(self):
        states, growth = [], []
        for index, q in enumerate([0,20,40,60,70,80,96]):
            self.step(q, 1+index*5000)
            states.append(self.model.state)
            growth.append(self.model.trend_q8)
        self.assertEqual(states, [0,0,1,1,1,2,2])
        self.assertEqual(growth, [0,1280,2240,2960,2860,2785,3113])
        # Clear growth through a gap, then six lower-target epochs recover one level at a time.
        now = 60002
        self.step(0, now)
        recovery = []
        for _ in range(6):
            now += 5000
            self.step(0, now)
            recovery.append(self.model.state)
        self.assertEqual(recovery, [2,2,1,1,1,0])

    def test_epoch_boundary_and_reactive_threshold(self):
        self.step(96, 1)
        self.assertEqual(self.model.state, 0)
        self.step(96, 5000)
        self.assertEqual(self.model.state, 0)
        self.step(96, 5001)
        self.assertEqual(self.model.state, 2)
        self.assertEqual(self.model.trend_q8, 0)
        self.step(0, 5002)
        self.assertEqual(self.model.state, 2)

    def test_projection_equality_and_q8_decay(self):
        # Starting from zero history: G=64*q, qN=floor(1.5*q), qF=3*q.
        for q, expected in [(31,0), (32,1), (63,1), (64,2)]:
            with self.subTest(q=q):
                self.seed(initialized=1,last_epoch=1)
                self.step(q,5001)
                self.assertEqual(self.model.state,expected)
        self.seed(initialized=1,last_epoch=1,prev_q=20,trend_q8=7)
        self.step(0,5001)
        self.assertEqual(self.model.trend_q8,6)
        self.step(0,10001)
        self.assertEqual(self.model.trend_q8,5)

    def test_gap_and_idle_boundaries_preserve_recovery(self):
        for elapsed, q, state, recovery in [
            (20000,0,1,0), (20001,0,2,2), (99999,0,2,2),
            (100000,63,0,0), (100000,64,2,2), (100001,96,2,2),
        ]:
            with self.subTest(elapsed=elapsed, q=q):
                self.seed(initialized=1, state=2, recovery_count=2, last_epoch=1,
                          last_report=1, sample_counter=1)
                self.step(q, elapsed+1)
                self.assertEqual((self.model.state,self.model.recovery_count), (state,recovery))

    def test_equal_or_higher_target_cancels_recovery(self):
        self.seed(initialized=1, state=1, recovery_count=2, prev_q=80, trend_q8=2048, last_epoch=1)
        self.step(80,5001)  # far=128; target WATCH equals committed state
        self.assertEqual((self.model.state,self.model.recovery_count), (1,0))
        self.seed(initialized=1, state=1, recovery_count=2, prev_q=96, last_epoch=1)
        self.step(96,5001)
        self.assertEqual((self.model.state,self.model.recovery_count), (2,0))

    def test_watch_mask_and_counter_wrap(self):
        self.seed(initialized=1, state=1, last_epoch=1, last_report=1)
        selected = [i for i in range(16) if self.step(0,i+2)[0]]
        self.assertEqual(selected, [0,4,8,12])
        self.seed(initialized=1, sample_counter=0xFFFFFFFF, last_epoch=1, last_report=1)
        self.assertFalse(self.step(0,2)[0])
        self.assertTrue(self.step(0,3)[0])
        self.assertEqual(self.model.sample_counter,1)

    def test_freshness_boundary_and_timestamp_wrap(self):
        self.seed(initialized=1, sample_counter=1, last_epoch=99999, last_report=1)
        self.assertFalse(self.step(0,100000)[0])
        inserted, reason, _ = self.step(0,100001)
        self.assertTrue(inserted)
        self.assertEqual(reason,4)
        self.seed(initialized=1, sample_counter=1, last_epoch=CLOCK_MASK-1999, last_report=CLOCK_MASK-99999)
        self.step(20,3000)
        self.assertEqual(self.model.trend_q8,1280)
        self.assertEqual(self.model.last_epoch,3000)

    def test_full_stack_does_not_advance_freshness(self):
        hops = [PTTHop(switch_id=i, timestamp_low=i) for i in range(8)]
        self.step(0,1,hops=hops)
        self.assertEqual(self.model.last_report,0)
        self.step(0,100000,hops=hops)
        self.assertEqual(self.model.last_report,0)
        inserted, reason, _ = self.step(0,100001)
        self.assertTrue(inserted)
        self.assertEqual(reason,4)

    def test_append_preserve_and_max_hops(self):
        for count in range(9):
            with self.subTest(count=count):
                self.sw.reset()
                self.model = Port()
                hops = [PTTHop(switch_id=i+10) for i in range(count)]
                self.step(0,1,hops=hops)
                # Not selected: downstream PTT payload must be identical.
                self.step(0,2,hops=hops)

    def test_port_isolation_and_full_width_queue_arithmetic(self):
        ports = {1:Port(),2:Port(),510:Port()}
        for index in range(12):
            for port, model in ports.items():
                q = (0x7FFFF if index % 2 else 0) if port == 510 else index*8 if port == 1 else 0
                self.step(q,1+index*5000,model=model,port=port)
        self.assertEqual(ports[2].state,0)
        self.assertEqual(ports[510].state,2)

    def test_seeded_random_trace(self):
        rng = random.Random(220926)
        now = 1
        for index in range(350):
            now = (now + rng.choice([0,1,4999,5000,5001,20000,20001,99999,100000])) & CLOCK_MASK
            q = rng.choice([0,1,63,64,95,96,97,127,128,0x7FFFF,rng.randrange(129)])
            with self.subTest(packet=index, q=q, now=now):
                self.step(q,now)

    def test_trace_observes_every_eligible_dequeue_without_changing_behavior(self):
        base = (1 << 44) - 1
        full = [PTTHop(switch_id=i + 10) for i in range(8)]
        # Equal clocks, a crossing between epochs, a second port, then a full stack.
        inputs = [
            (1, 0, base, None),
            (1, 100, base, None),
            (2, 0, base + 1, None),
            (1, 40, base + 5000, None),
            (1, 80, base + 10000, full),
            (1, 90, base + 10001, full[:1]),
        ]
        with tempfile.TemporaryDirectory() as d:
            binary = compile_adapter(d, ROOT/"config/default.yaml", "-DPTT_QUEUE_TRACE")
            with Switch(binary, log_level="info") as traced:
                for port, q, now, hops in inputs:
                    pkt = packet(q, now, hops=hops)
                    for sw in (self.sw, traced):
                        sw.forward(port)
                    self.assertEqual(self.sw.exchange(pkt), traced.exchange(pkt))
                    for name in self.model.registers():
                        self.assertEqual(self.sw.read(name, port), traced.read(name, port))
                rows = list(read_queue_log(Path(traced.log.name)))

        self.assertEqual([(r.egress_port, r.qdepth, r.egress_ts_us) for r in rows],
                         [(port, q, now) for port, q, now, _ in inputs])
        self.assertEqual([r.port_seq for r in rows], [1, 2, 1, 3, 4, 5])
        self.assertEqual([r.normal_epoch for r in rows], [0, 0, 0, 1, 1, 0])
        self.assertEqual([r.state for r in rows], [0, 0, 0, 1, 2, 2])
        self.assertEqual([r.selected for r in rows], [1, 0, 1, 0, 1, 1])
        self.assertEqual([r.inserted for r in rows], [1, 0, 1, 0, 0, 1])
        self.assertEqual([r.ptt_bytes for r in rows], [20, 0, 20, 0, 104, 32])

    def test_change_thresholds_track_only_successful_reports(self):
        for asymmetric in (False, True):
            cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
            if not asymmetric:
                del cfg["change"]["fall_packets"]
            with self.subTest(asymmetric=asymmetric), tempfile.TemporaryDirectory() as d:
                config = Path(d) / "change.yaml"
                config.write_text(yaml.safe_dump(cfg))
                binary = compile_adapter(d, config)
                old_sw, old_cfg = self.sw, self.cfg
                with Switch(binary) as sw:
                    self.sw, self.cfg = sw, cfg
                    try:
                        self.model = Port()
                        full = [PTTHop() for _ in range(8)]
                        self.assertFalse(self.step(10, 0, hops=full)[0])
                        self.assertEqual(self.step(10, 1)[:2], (True, 5))
                        self.assertFalse(self.step(12, 2)[0])
                        self.assertFalse(self.step(13, 3, hops=full)[0])
                        self.assertEqual(self.step(13, 4)[:2], (True, 6))
                        self.assertEqual(self.step(10, 5)[0], not asymmetric)
                        self.assertEqual(self.step(5, 6)[:2], (True, 7))
                        self.assertEqual(self.step(5, 100006)[:2], (True, 4))
                        # Force WATCH and BURST at real epoch boundaries.
                        self.step(30, 105006)
                        self.assertEqual(self.model.state, 1)
                        self.assertFalse(self.step(31, 105007)[0])
                        self.assertTrue(self.step(32, 105008)[0])
                        self.step(90, 110006)
                        self.assertEqual(self.model.state, 2)
                        self.assertFalse(self.step(90, 110007)[0])
                        self.assertTrue(self.step(91, 110008)[0])
                        other = Port()
                        self.step(0x7FFFF, CLOCK_MASK - 1, model=other, port=2)
                        self.assertEqual(other.report_code, 1 << 19)
                        self.step(0, 3, model=other, port=2)
                        self.assert_registers()
                    finally:
                        self.sw, self.cfg = old_sw, old_cfg

    def test_falling_limit_uses_current_depth_even_between_epochs(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        change = cfg["change"]
        change["low_fall_packets"] = change.pop("fall_packets")
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "gated.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    self.model = Port()
                    self.step(0, 0)
                    self.step(96, 5000)
                    self.assertEqual(self.model.state, 2)
                    self.assertEqual(self.step(95, 5001)[:2], (True, 7))
                    self.step(65, 5002)
                    full = [PTTHop() for _ in range(8)]
                    self.assertFalse(self.step(64, 5003, hops=full)[0])
                    self.assertEqual(self.step(64, 5004)[:2], (True, 7))
                    self.assertFalse(self.step(63, 5005)[0])
                    self.assertFalse(self.step(57, 5006)[0])
                    self.assertEqual(self.step(56, 5007)[:2], (True, 7))
                    self.assertEqual(self.step(57, 5008)[:2], (True, 6))
                    self.assertEqual(self.model.state, 2)
                    self.assertEqual(self.step(57, 105008)[:2], (True, 4))
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_quiet_watch_floor_between_epochs(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["change"] = {"quiet_packets": 8, "watch_packets": 2,
                         "low_fall_packets": 8, "watch_at_release": True}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "floor.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    self.step(62, 0)
                    self.assertFalse(self.step(63, 1)[0])
                    self.assertEqual(self.step(64, 2)[:2], (True, 6))
                    self.assertFalse(self.step(65, 3)[0])
                    full = [PTTHop() for _ in range(8)]
                    self.assertFalse(self.step(66, 4, hops=full)[0])
                    self.assertEqual(self.step(66, 5)[:2], (True, 6))
                    self.assertEqual(self.step(64, 6)[:2], (True, 7))
                    self.assertFalse(self.step(62, 7)[0])
                    self.assertEqual(self.model.state, 0)
                    self.step(96, 5000)
                    self.assertEqual(self.model.state, 2)
                    self.assertEqual(self.step(95, 5001)[:2], (True, 7))
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_port_epoch_and_gap_reset_boundaries(self):
        cfg = dict(self.cfg, port_epoch={"switch_id": 1, "egress_port": 2, "epoch_us": 2500})
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "port.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    other = Port()
                    for q, now in [(0, 0), (12, 2499), (24, 2500)]:
                        self.step(q, now)
                        self.step(q, now, model=other, port=2)
                    self.assertEqual((self.model.last_epoch, other.last_epoch), (0, 2500))
                    self.step(30, 12500, model=other, port=2)
                    self.assertGreater(other.trend_q8, 0)
                    self.step(40, 22501, model=other, port=2)
                    self.assertEqual(other.trend_q8, 0)
                    self.step(30, 12500)
                    self.assertGreater(self.model.trend_q8, 0)
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_local_horizons_drive_transitions_and_transmitted_projection(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["port_epoch"] = {"switch_id": 1, "egress_port": 2, "epoch_us": 5000,
                             "near_horizon": 8, "far_horizon": 32}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "projection.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    other = Port()
                    for q, now in [(0, 0), (12, 5000)]:
                        self.step(q, now)
                        self.step(q, now, model=other, port=2)
                    self.assertEqual((self.model.state, other.state), (0, 1))
                    # An inter-epoch WATCH report carries the local far projection.
                    self.assertTrue(self.step(14, 5001, model=other, port=2)[0])
                    self.step(42, 10000)
                    self.step(42, 10000, model=other, port=2)
                    self.assertEqual((self.model.state, other.state), (1, 2))
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_depth_watch_and_predictive_burst(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["predictor"].update(near_horizon=1, far_horizon=16)
        cfg["change"] = {"quiet_packets": 6, "watch_packets": 2, "low_fall_packets": 8}
        cfg["watch_depth"] = {"packets": 56, "rule": "margin"}
        cfg["port_epoch"] = {"switch_id": 1, "egress_port": 2, "epoch_us": 2500,
                             "near_horizon": 1, "far_horizon": 32}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "hybrid.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    other = Port()
                    # Both far projections pass 96 at depth 20. Port 2 watches at 16.
                    for q, now in [(0, 0), (15, 2500), (20, 5000)]:
                        self.step(q, now)
                        self.step(q, now, model=other, port=2)
                    self.assertEqual((self.model.state, other.state), (0, 1))
                    self.step(56, 10000)
                    self.assertEqual(self.model.state, 1)
                    # Near prediction enters BURST before the actual crossing.
                    self.step(90, 15000)
                    self.assertEqual(self.model.state, 2)
                    for now in (20000, 25000, 30000):
                        self.step(56, now)
                    self.assertEqual(self.model.state, 1)
                    self.step(96, 35000)
                    self.assertEqual(self.model.state, 2)
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_rate_scaled_depth_pair_ignores_projections_and_recovers(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["change"] = {"quiet_packets": 6, "watch_packets": 2, "low_fall_packets": 8}
        cfg["watch_depth"] = {"packets": 56, "rule": "margin"}
        cfg["burst_depth"] = {"packets": 72, "rule": "delay"}
        cfg["port_epoch"] = {"switch_id": 1, "egress_port": 2, "epoch_us": 2500}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "depth.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    # The scaled port has WATCH at 16 and BURST at 96.
                    other = Port()
                    for i, (q, state) in enumerate(((0, 0), (15, 0), (16, 1), (95, 1),
                                                    (96, 2), (16, 2), (16, 2), (16, 1))):
                        self.step(q, i * 2500, model=other, port=2)
                        self.assertEqual(other.state, state)
                    for i, (q, state) in enumerate(((0, 0), (55, 0), (56, 1), (71, 1), (72, 2))):
                        self.step(q, i * 5000)
                        self.assertEqual(self.model.state, state)
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    @contextmanager
    def change_pipeline(self, **options):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["predictor"].update(near_horizon=1, far_horizon=2)
        cfg["port_epoch"] = {"switch_id": 1, "egress_port": 2, "epoch_us": 2500,
                             "near_horizon": 1, "far_horizon": 4}
        cfg["change"] = {"quiet_packets": 6, "watch_packets": 2,
                         "low_fall_packets": 8, **options}
        if options.get("per_departure"):
            cfg["watch_depth"] = {"packets": 64, "rule": "margin"}
            cfg["burst_depth"] = {"packets": 80, "rule": "depth"}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "change.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    yield
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_immediate_recovery_skips_watch_only_at_normal_updates(self):
        with self.change_pipeline(immediate_recovery=True):
            for q, now, state in ((0, 0, 0), (96, 5000, 2), (2, 9999, 2),
                                  (2, 10000, 0), (96, 15000, 2), (0, 35001, 2),
                                  (0, 40001, 0), (96, 45001, 2), (0, 145001, 0)):
                self.step(q, now)
                self.assertEqual((self.model.state, self.model.recovery_count), (state, 0))

    def test_depth_selects_state_on_every_departure(self):
        with self.change_pipeline(per_departure=True):
            for q, now, state, sent in ((80, 0, 2, True), (79, 0, 1, False),
                                       (78, 1, 1, True), (63, 2, 0, True),
                                       (64, 3, 1, False), (66, 4, 1, True),
                                       (80, 5000, 2, True), (79, 5001, 1, False),
                                       (78, 5002, 1, True), (96, 105002, 2, True),
                                       (0, 205002, 0, True), (0, 305002, 0, True)):
                self.assertEqual(self.step(q, now)[0], sent)
                self.assertEqual((self.model.state, self.model.recovery_count), (state, 0))
            # The second port converts the WATCH margin to 32 packets.
            other = Port()
            for q, state in ((31, 0), (32, 1), (80, 2), (31, 0)):
                self.step(q, 123, model=other, port=2)
                self.assertEqual(other.state, state)

    def test_instantaneous_watch_only_from_quiet(self):
        cfg = yaml.safe_load((ROOT / "config/change.yaml").read_text())
        cfg["predictor"].update(near_horizon=1, far_horizon=16)
        cfg["change"] = {"quiet_packets": 8, "watch_packets": 2,
                         "low_fall_packets": 8, "fast_watch": True}
        cfg["port_epoch"] = {"switch_id": 1, "egress_port": 2, "epoch_us": 2500,
                             "near_horizon": 1, "far_horizon": 32}
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "fast.yaml"
            config.write_text(yaml.safe_dump(cfg))
            old_sw, old_cfg = self.sw, self.cfg
            with Switch(compile_adapter(d, config)) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    other = Port()
                    for q, now in ((0, 0), (3, 2500)):
                        self.step(q, now)
                        self.step(q, now, model=other, port=2)
                    self.assertEqual((self.model.state, other.state), (0, 1))
                    # The instantaneous projection reaches 102, but the header carries 30.
                    self.assertTrue(self.step(6, 5000)[0])
                    self.assertEqual((self.model.state, self.model.trend_q8), (1, 384))
                    # A second fast rise cannot restart recovery while in WATCH.
                    self.step(12, 10000)
                    self.assertEqual(self.model.recovery_count, 1)
                    self.step(12, 15000)
                    self.step(12, 20000)
                    self.assertEqual(self.model.state, 0)
                    self.step(90, 25000)
                    self.assertEqual(self.model.state, 2)
                finally:
                    self.sw, self.cfg = old_sw, old_cfg

    def test_alternate_configuration_is_executed(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["predictor"].update(epoch_us=1000, ewma_alpha_shift=3, near_horizon=4, far_horizon=16)
        cfg["fsm"]["recovery_epochs"] = 2
        cfg["sampling"].update(quiet_mask=15,watch_mask=1)
        cfg["packet"]["max_hops"] = 4
        with tempfile.TemporaryDirectory() as d:
            config = Path(d)/"alternate.yaml"
            config.write_text(yaml.safe_dump(cfg))
            binary = compile_adapter(d,config)
            previous_sw, previous_cfg = self.sw, self.cfg
            with Switch(binary) as sw:
                self.sw, self.cfg = sw, cfg
                try:
                    self.model = Port()
                    for index,q in enumerate([0,20,40,60,80,96,0,0,0,0,0]):
                        self.step(q,1+index*1000)
                    self.step(0,12001,hops=[PTTHop() for _ in range(4)])
                finally:
                    self.sw,self.cfg = previous_sw,previous_cfg
