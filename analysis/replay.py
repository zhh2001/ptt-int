"""Replay sampling policies over both monitored transmissions of each T1 packet."""

import csv
from typing import NamedTuple

from analysis.model import CLOCK_MASK, Port
from analysis.reconstruction import Dequeue, read_t1


class Policy(NamedTuple):
    name: str
    args: tuple = ()

    @property
    def label(self):
        return "-".join(map(str, (self.name, *self.args)))


def candidates(cfg):
    threshold = cfg["queue"]["event_threshold_packets"]
    for near in (1, 2, 4, 8):
        for far in (2, 4, 8, 16):
            if near < far:
                yield Policy("ptt", (near, far))
    for burst in range(threshold, 0, -4):
        for watch in range(burst, 0, -4):
            yield Policy("fixed", (watch, burst))
    for delta in range(1, 33):
        yield Policy("delta", (delta,))
    for period in range(2, 33):
        yield Policy("periodic", (period,))
    yield Policy("reactive")
    yield Policy("full")


class Sampler:
    """One sampler per switch egress. The comparison workload fits two records."""

    def __init__(self, policy, cfg):
        self.policy = policy
        self.cfg = cfg
        self.port = Port()
        self.last_depth = None
        if policy.name == "ptt":
            near, far = policy.args
            predictor = dict(cfg["predictor"], near_horizon=near, far_horizon=far)
            self.cfg = dict(cfg, predictor=predictor)

    def step(self, point):
        q, now = point.qdepth, point.egress_ts_us
        port, cfg = self.port, self.cfg
        name, args = self.policy
        if name in ("ptt", "fixed"):
            fixed = args if name == "fixed" else None
            return port.step(q, now, cfg, fixed=fixed)[0]

        if name == "full":
            return True
        if name == "periodic":
            emit = port.sample_counter % args[0] == 0
        elif name == "delta":
            emit = self.last_depth is None or abs(q - self.last_depth) >= args[0]
        elif name == "reactive":
            port.state = 2 if q >= cfg["queue"]["event_threshold_packets"] else 0
            emit = port.state == 2 or (port.sample_counter & cfg["sampling"]["quiet_mask"]) == 0
        else:
            raise ValueError(f"unknown policy {name}")
        port.sample_counter += 1
        if emit or ((now - port.last_report) & CLOCK_MASK) >= cfg["freshness"]["max_silence_us"]:
            port.last_report = now
            self.last_depth = q
            return True
        return False


class Trace(NamedTuple):
    upstream: list[Dequeue]
    bottleneck: list[Dequeue]
    original_bytes: int
    measured_bytes: int


def load_trace(run):
    ports = {1: [], 2: []}
    for point in read_t1(run):
        ports[point.switch_id].append(point)
    for points in ports.values():
        if any(p.egress_port != 2 or p.port_seq != i for i, p in enumerate(points, 1)):
            raise ValueError("replay requires an ordered T1 stream on port 2")
    if not ports[1] or len(ports[1]) != len(ports[2]):
        raise ValueError("replay requires lossless delivery on both links")
    original = measured = 0
    with (run / "queue_trace.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            extra = int(row["ptt_bytes"])
            original += int(row["ipv4_bytes"]) - extra
            measured += extra
    return Trace(ports[1], ports[2], original, measured)


def link_bytes(first, second):
    """Count the shim once on each link that carries any records."""
    return (20 if first else 0) + (8 + 12 * (first + second) if first or second else 0)


class Replay(NamedTuple):
    points: list[Dequeue]
    extra_bytes: list[int]
    states: list[int]


def replay(trace, policy, cfg, *, verify=False):
    if cfg["packet"]["max_hops"] < 2:
        raise ValueError("T1 comparison requires space for both hops")
    first, second = Sampler(policy, cfg), Sampler(policy, cfg)
    points, extra, states = [], [], []
    for a, b in zip(trace.upstream, trace.bottleneck, strict=True):
        upstream = first.step(a)
        downstream = second.step(b)
        if verify and (
            (a.sample, b.sample)
            != (a.qdepth if upstream else None, b.qdepth if downstream else None)
        ):
            raise ValueError(f"replay differs from received records at packet {b.port_seq}")
        extra.append(link_bytes(upstream, downstream))
        points.append(b._replace(sample=b.qdepth if downstream else None))
        states.append(second.port.state)
    if verify and sum(extra) != trace.measured_bytes:
        raise ValueError("replay differs from the measured link cost")
    return Replay(points, extra, states)
