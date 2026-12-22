"""Integer port model shared by BMv2 conformance tests and trace replay."""
from dataclasses import asdict, dataclass

from control.generate_p4_params import rate_threshold

CLOCK_MASK = (1 << 48) - 1


def port_config(cfg, switch_id, egress_port):
    override = cfg.get("port_epoch")
    if override and (switch_id, egress_port) == (override["switch_id"], override["egress_port"]):
        predictor = dict(cfg["predictor"], epoch_us=override["epoch_us"])
        if "near_horizon" in override:
            predictor.update(near_horizon=override["near_horizon"], far_horizon=override["far_horizon"])
        for section in ("watch_depth", "burst_depth"):
            if section not in cfg:
                continue
            w = cfg[section]
            depth = rate_threshold(w["packets"], w["rule"], cfg["queue"]["event_threshold_packets"],
                                   cfg["predictor"]["epoch_us"], override["epoch_us"])
            cfg = {**cfg, section: dict(w, packets=depth)}
        return dict(cfg, predictor=predictor)
    return cfg


@dataclass
class Port:
    prev_q: int = 0
    trend_q8: int = 0
    last_epoch: int = 0
    state: int = 0
    recovery_count: int = 0
    sample_counter: int = 0
    last_report: int = 0
    initialized: int = 0
    report_code: int | None = None

    def step(self, q, now, cfg, can_insert=True, *, fixed=None, immediate_recovery=False):
        p, f = cfg["predictor"], cfg["fsm"]
        change = cfg.get("change", {})
        immediate_recovery = immediate_recovery or change.get("immediate_recovery", False)
        direct = change.get("per_departure", False)
        if not self.initialized:
            self.prev_q, self.last_epoch, self.initialized = q, now, 1
            self.trend_q8 = self.recovery_count = self.state = 0
            self.sample_counter = self.last_report = 0
        dt = (now - self.last_epoch) & CLOCK_MASK
        if dt >= p["epoch_us"]:
            if dt >= f["idle_reset_us"] and q < cfg["queue"]["release_threshold_packets"]:
                self.trend_q8 = self.recovery_count = self.state = 0
                self.prev_q = q
            elif dt > f["gap_reset_multiple"] * p["epoch_us"]:
                self.trend_q8 = 0
                self.prev_q = q
            else:
                divisor = 2 ** p["ewma_alpha_shift"]
                delta = max(q - self.prev_q, 0)
                self.trend_q8 = (self.trend_q8 - self.trend_q8 // divisor
                                 + delta * (256 // divisor))
                if not direct:
                    near = q + p["near_horizon"] * self.trend_q8 // 256
                    far = q + p["far_horizon"] * self.trend_q8 // 256
                    threshold = cfg["queue"]["event_threshold_packets"]
                    # Each trigger can use its projection or a configured depth in replay.
                    watch, burst = fixed if fixed is not None else (None, None)
                    if fixed is None and "watch_depth" in cfg:
                        watch = cfg["watch_depth"]["packets"]
                        if "burst_depth" in cfg:
                            burst = cfg["burst_depth"]["packets"]
                    enter_burst = (q >= threshold or near >= threshold) if burst is None else q >= burst
                    enter_watch = far >= threshold if watch is None else q >= watch
                    if watch is None and self.state == 0 and change.get("fast_watch"):
                        enter_watch |= q + p["far_horizon"] * delta >= threshold
                    target = 2 if enter_burst else (1 if enter_watch else 0)
                    if immediate_recovery or target >= self.state:
                        self.state, self.recovery_count = target, 0
                    else:
                        self.recovery_count += 1
                        if self.recovery_count == f["recovery_epochs"]:
                            self.state -= 1
                            self.recovery_count = 0
                self.prev_q = q
            self.last_epoch = now
        if direct:
            watch = cfg["watch_depth"]["packets"]
            burst = cfg["burst_depth"]["packets"]
            self.state = 2 if q >= burst else int(q >= watch)
        if change:
            if self.report_code is None:
                self.report_code = 0
            limit = (change["quiet_packets"], change["watch_packets"], 1)[self.state]
            if (self.state == 0 and change.get("watch_at_release")
                    and q >= cfg["queue"]["release_threshold_packets"]):
                limit = change["watch_packets"]
            if not self.report_code:
                emit, reason = True, 5
            else:
                diff = q + 1 - self.report_code
                if diff < 0:
                    limit = change.get("fall_packets", limit)
                    if q < cfg["queue"]["release_threshold_packets"]:
                        limit = change.get("low_fall_packets", limit)
                emit, reason = abs(diff) >= limit, 6 if diff >= 0 else 7
        else:
            period = cfg["sampling"]["watch_mask" if self.state == 1 else "quiet_mask"] + 1
            emit = self.state == 2 or self.sample_counter % period == 0
            reason = (3 if q >= cfg["queue"]["event_threshold_packets"] else 2) if self.state == 2 else self.state
        self.sample_counter = (self.sample_counter + 1) % (1 << 32)
        if not emit and ((now - self.last_report) & CLOCK_MASK) >= cfg["freshness"]["max_silence_us"]:
            emit, reason = True, 4
        if emit and can_insert:
            self.last_report = now
            if change:
                self.report_code = q + 1
        far = q + p["far_horizon"] * self.trend_q8 // 256
        return emit, reason, min(far, 0x7FFFF)

    def registers(self):
        return {name: value for name, value in asdict(self).items() if value is not None}
