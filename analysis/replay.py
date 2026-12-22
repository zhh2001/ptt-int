"""Replay sampling policies over both monitored transmissions of each T1 packet."""

import csv
from typing import NamedTuple

from analysis.model import CLOCK_MASK, Port, port_config
from analysis.reconstruction import Dequeue, read_t1
from control.generate_p4_params import rate_threshold

DEPTH_POLICIES = {
    "ratelevel": "levelgated",
    "ratefloor": "levelfloor",
    "instant": "direct",
    "epoch": "sampled",
}


class Policy(NamedTuple):
    name: str
    args: tuple = ()

    @property
    def label(self):
        return "-".join(map(str, (self.name, *self.args)))


def level_policy(policy, cfg, port):
    """Resolve the rate-aware trigger once per port, before packet replay."""
    watch, burst, quiet, rise, fall, w_rule, b_rule = policy.args
    local = cfg["port_epoch"]
    if port == (local["switch_id"], local["egress_port"]):
        event = cfg["queue"]["event_threshold_packets"]
        reference = cfg["predictor"]["epoch_us"]
        watch = rate_threshold(watch, w_rule, event, reference, local["epoch_us"])
        burst = rate_threshold(burst, b_rule, event, reference, local["epoch_us"])
    return Policy(DEPTH_POLICIES[policy.name], (watch, burst, quiet, rise, fall))


def online_policy(cfg):
    p = cfg["predictor"]
    horizons = (p["near_horizon"], p["far_horizon"])
    if "change" in cfg:
        c = cfg["change"]
        args = (*horizons, c["quiet_packets"], c["watch_packets"])
        if "low_fall_packets" in c:
            if "burst_depth" in cfg:
                w, b = cfg["watch_depth"], cfg["burst_depth"]
                name = "ratefloor" if c.get("watch_at_release") else "ratelevel"
                if c.get("per_departure"):
                    name = "instant"
                return Policy(name, (w["packets"], b["packets"], *args[2:],
                                     c["low_fall_packets"], w["rule"], b["rule"]))
            if c.get("immediate_recovery"):
                return Policy("prompt", (*args, c["low_fall_packets"]))
            if c.get("fast_watch"):
                return Policy("fast", (*args, c["low_fall_packets"]))
            if "watch_depth" in cfg and not c.get("watch_at_release"):
                w = cfg["watch_depth"]
                return Policy(
                    "hybrid",
                    (
                        p["near_horizon"],
                        w["packets"],
                        c["quiet_packets"],
                        c["watch_packets"],
                        c["low_fall_packets"],
                        w["rule"],
                    ),
                )
            name = "floor" if c.get("watch_at_release") else "gated"
            return Policy(name, (*args, c["low_fall_packets"]))
        if "fall_packets" in c:
            return Policy("asym", (*args, c["fall_packets"]))
        return Policy("adaptive", args)
    return Policy("ptt", horizons)


def candidates(cfg):
    threshold = cfg["queue"]["event_threshold_packets"]
    horizons = [(n, f) for n in (1, 2, 4, 8) for f in (2, 4, 8, 16) if n < f]
    levels = [(w, b) for b in range(threshold, 0, -4) for w in range(b, 0, -4)]
    for pair in horizons:
        yield Policy("ptt", pair)
    for pair in levels:
        yield Policy("fixed", pair)
    if "change" in cfg:
        for quiet in (3, 4, 6, 8):
            for pair in horizons:
                for name, watch in (("adaptive", 2), ("binary", quiet), ("early", 1)):
                    yield Policy(name, (*pair, quiet, watch))
                for name, watch in (("asym", 2), ("binaryasym", quiet), ("earlyasym", 1)):
                    yield Policy(name, (*pair, quiet, watch, 8))
            for pair in levels:
                yield Policy("level", (*pair, quiet, 2))
                yield Policy("levelasym", (*pair, quiet, 2, 8))
        for rise in range(1, 9):
            yield Policy("directional", (rise, 8))
    for delta in range(1, 33):
        yield Policy("delta", (delta,))
    for period in range(2, 33):
        yield Policy("periodic", (period,))
    yield Policy("reactive")
    yield Policy("full")


class Sampler:
    """One sampler per switch egress. The comparison workload fits two records."""

    def __init__(self, policy, cfg, *, port=None):
        # Explicit depth policies carry their own thresholds. Counterfactual
        # samplers must not inherit the deployed policy's triggers.
        if "watch_depth" in cfg and (
            policy.name in DEPTH_POLICIES or policy.name == "hybrid" or policy != online_policy(cfg)
        ):
            cfg = cfg.copy()
            del cfg["watch_depth"]
            cfg.pop("burst_depth", None)
        if policy.name == "hybrid":
            near, depth, quiet, watch, fall, rule = policy.args
            cfg = dict(cfg, watch_depth={"packets": depth, "rule": rule})
            policy = Policy("gated", (near, cfg["predictor"]["far_horizon"], quiet, watch, fall))
        if policy.name in DEPTH_POLICIES:
            policy = level_policy(policy, cfg, port)
        self.policy = policy
        self.immediate_recovery = policy.name in ("sampled", "prompt")
        if self.immediate_recovery:
            base = "levelgated" if policy.name == "sampled" else "gated"
            policy = Policy(base, policy.args)
        # A trace captured with change sampling can also replay the original masks.
        self.cfg = cfg.copy()
        self.cfg.pop("change", None)
        self.port = Port()
        self.last_depth = None
        self.fixed = None
        self.uses_fsm = policy.name in (
            "ptt",
            "fixed",
            "adaptive",
            "level",
            "binary",
            "early",
            "asym",
            "levelasym",
            "gated",
            "fast",
            "levelgated",
            "floor",
            "levelfloor",
            "binaryasym",
            "earlyasym",
        )
        if self.uses_fsm:
            a, b, *limits = policy.args
            if policy.name in ("fixed", "level", "levelasym", "levelgated", "levelfloor"):
                self.fixed = (a, b)
            else:
                self.cfg["predictor"] = dict(cfg["predictor"], near_horizon=a, far_horizon=b)
            if limits:
                self.cfg["change"] = {"quiet_packets": limits[0], "watch_packets": limits[1]}
                if len(limits) == 3:
                    key = (
                        "low_fall_packets"
                        if policy.name in ("gated", "levelgated", "floor", "levelfloor", "fast")
                        else "fall_packets"
                    )
                    self.cfg["change"][key] = limits[2]
                    if policy.name in ("floor", "levelfloor"):
                        self.cfg["change"]["watch_at_release"] = True
                    if policy.name == "fast":
                        self.cfg["change"]["fast_watch"] = True

        # A port-specific horizon overrides only the requested egress of the base policy.
        if port is not None:
            self.cfg = port_config(self.cfg, *port)

    def step(self, point):
        q, now = point.qdepth, point.egress_ts_us
        port, cfg = self.port, self.cfg
        name, args = self.policy
        if self.uses_fsm:
            return port.step(
                q, now, cfg, fixed=self.fixed, immediate_recovery=self.immediate_recovery
            )[0]

        if name == "full":
            return True
        if name == "periodic":
            emit = port.sample_counter % args[0] == 0
        elif name == "direct":
            watch, burst, quiet_limit, watch_limit, fall_limit = args
            release = cfg["queue"]["release_threshold_packets"]
            port.state = 2 if q >= burst else int(q >= watch)
            limit = (quiet_limit, watch_limit, 1)[port.state]
            if self.last_depth is not None and q < self.last_depth and q < release:
                limit = fall_limit
            emit = self.last_depth is None or abs(q - self.last_depth) >= limit
        elif name in ("delta", "directional"):
            rise, fall = args[0], args[-1]
            emit = (
                self.last_depth is None
                or q - self.last_depth >= rise
                or self.last_depth - q >= fall
            )
        elif name == "reactive":
            port.state = 2 if q >= cfg["queue"]["event_threshold_packets"] else 0
            period = args[0] if args else cfg["sampling"]["quiet_mask"] + 1
            emit = port.state == 2 or port.sample_counter % period == 0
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
    first = Sampler(policy, cfg, port=(1, 2))
    second = Sampler(policy, cfg, port=(2, 2))
    return replay_samplers(trace, first, second, verify=verify)


def replay_samplers(trace, first, second, *, verify=False):
    """Run two configured egress samplers on the same ordered packet stream."""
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
