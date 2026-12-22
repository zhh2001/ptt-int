#!/usr/bin/env python3
"""Validate configuration and generate the constants consumed by p4c."""
import argparse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = {
    "queue": {"capacity_packets", "event_threshold_packets", "release_threshold_packets"},
    "predictor": {"epoch_us", "ewma_alpha_shift", "near_horizon", "far_horizon"},
    "fsm": {"recovery_epochs", "gap_reset_multiple", "idle_reset_us"},
    "sampling": {"quiet_mask", "watch_mask"},
    "freshness": {"max_silence_us"},
    "packet": {"int_port", "max_hops"},
}


CHANGE_FLAGS = {"watch_at_release", "fast_watch", "immediate_recovery", "per_departure"}


def rate_threshold(depth, rule, event, reference_us, local_us):
    """Use the inverse epoch ratio to convert reference depths to local packet counts."""
    if rule == "delay":
        depth = depth * reference_us // local_us
    elif rule == "margin":
        depth = event - (event - depth) * reference_us // local_us
    elif rule != "depth":
        raise ValueError(f"unknown threshold rule {rule}")
    return min(event, max(1, depth))


def horizon_shifts(predictor):
    near, far = predictor["near_horizon"], predictor["far_horizon"]
    if not 1 <= near < far <= 256 or any(h & (h - 1) for h in (near, far)):
        raise ValueError("horizons must be ordered powers of two in [1, 256]")
    # Q8 projection divides the trend by 256 / horizon.
    return 8 - (near.bit_length() - 1), 8 - (far.bit_length() - 1)


def parameters(cfg):
    schema = SCHEMA
    if isinstance(cfg, dict) and "change" in cfg:
        fields = {"quiet_packets", "watch_packets"}
        if isinstance(cfg["change"], dict):
            if "low_fall_packets" in cfg["change"]:
                fields.add("low_fall_packets")
                fields.update(CHANGE_FLAGS.intersection(cfg["change"]))
            elif "fall_packets" in cfg["change"]:
                fields.add("fall_packets")
        schema = dict(SCHEMA, change=fields)
    if isinstance(cfg, dict) and "port_epoch" in cfg:
        fields = {"switch_id", "egress_port", "epoch_us"}
        if isinstance(cfg["port_epoch"], dict) and "near_horizon" in cfg["port_epoch"]:
            fields.update(("near_horizon", "far_horizon"))
        schema = dict(schema, port_epoch=fields)
    if isinstance(cfg, dict) and "watch_depth" in cfg:
        schema = dict(schema, watch_depth={"packets", "rule"})
        if "burst_depth" in cfg:
            schema = dict(schema, burst_depth={"packets", "rule"})
    if not isinstance(cfg, dict) or set(cfg) != set(schema):
        raise ValueError("configuration sections must match the default schema")
    for section, keys in schema.items():
        values = cfg[section]
        if not isinstance(values, dict) or set(values) != keys:
            raise ValueError(f"{section}: expected keys {sorted(keys)}")
        if section in ("watch_depth", "burst_depth"):
            if type(values["packets"]) is not int or values["rule"] not in ("depth", "delay", "margin"):
                raise ValueError(f"{section} requires integer packets and a depth, delay or margin rule")
            continue
        for flag in CHANGE_FLAGS.intersection(values):
            if type(values[flag]) is not bool:
                raise ValueError(f"{flag} must be a boolean")
        if any(type(value) is not int for key, value in values.items() if key not in CHANGE_FLAGS):
            raise ValueError(f"{section}: parameters must be integers")
    q, p, f, s, t, pkt = (cfg[k] for k in SCHEMA)
    if not 0 <= q["release_threshold_packets"] < q["event_threshold_packets"] <= q["capacity_packets"] <= 0x7FFFF:
        raise ValueError("require 0 <= release < event <= capacity <= 524287")
    if not 1 <= p["ewma_alpha_shift"] <= 8:
        raise ValueError("Q8 EWMA requires alpha shift in [1, 8]")
    near_shift, far_shift = horizon_shifts(p)
    epoch = p["epoch_us"]
    gap = epoch * f["gap_reset_multiple"]
    if not 0 < epoch < gap < f["idle_reset_us"] < (1 << 47):
        raise ValueError("require 0 < epoch < gap < idle < 2^47 microseconds")
    if not 1 <= f["recovery_epochs"] <= 255:
        raise ValueError("recovery count must fit in 8 bits and be positive")
    if not 0 < t["max_silence_us"] < (1 << 47):
        raise ValueError("maximum silence must be in (0, 2^47) microseconds")
    if not 0 <= s["watch_mask"] < s["quiet_mask"] <= 0xFFFFFFFF or any(v & (v + 1) for v in s.values()):
        raise ValueError("sampling masks must be 2^n-1, with WATCH < QUIET")
    if not 1 <= pkt["int_port"] <= 65535 or not 1 <= pkt["max_hops"] <= 8:
        raise ValueError("INT port must be in [1, 65535], max_hops in [1, 8]")
    extra = {}
    if "change" in cfg:
        quiet, watch = cfg["change"]["quiet_packets"], cfg["change"]["watch_packets"]
        if not 1 <= watch <= quiet <= q["capacity_packets"]:
            raise ValueError("require 1 <= WATCH change <= QUIET change <= capacity")
        extra = {"CHANGE_QUIET": quiet, "CHANGE_WATCH": watch}
        change = cfg["change"]
        if change.get("immediate_recovery") or change.get("per_departure"):
            if sum(bool(change.get(k)) for k in CHANGE_FLAGS) > 1:
                raise ValueError("state update options cannot be combined with other change flags")
            if change.get("per_departure"):
                if "burst_depth" not in cfg:
                    raise ValueError("per_departure requires WATCH and BURST depth thresholds")
                extra["PER_DEPARTURE_DEPTH"] = 1
            else:
                if "watch_depth" in cfg:
                    raise ValueError("immediate_recovery requires predictive state selection")
                extra["IMMEDIATE_RECOVERY"] = 1
        if cfg["change"].get("watch_at_release"):
            extra["CHANGE_WATCH_AT_RELEASE"] = 1
        if cfg["change"].get("fast_watch"):
            if "watch_depth" in cfg or cfg["change"].get("watch_at_release"):
                raise ValueError("fast_watch requires predictive WATCH without a high-depth floor")
            extra["FAST_WATCH"] = 1
        for key, macro in (("fall_packets", "CHANGE_FALL"), ("low_fall_packets", "CHANGE_LOW_FALL")):
            if key in cfg["change"]:
                fall = cfg["change"][key]
                if not quiet <= fall <= q["capacity_packets"]:
                    raise ValueError("require QUIET change <= falling change <= capacity")
                extra[macro] = fall
    if "port_epoch" in cfg:
        override = cfg["port_epoch"]
        interval = override["epoch_us"]
        port_gap = interval * f["gap_reset_multiple"]
        if not 0 <= override["switch_id"] < (1 << 12) or not 0 <= override["egress_port"] < 511:
            raise ValueError("port_epoch requires a 12-bit switch ID and an egress port in [0, 510]")
        if not 0 < interval < port_gap < f["idle_reset_us"]:
            raise ValueError("port_epoch requires 0 < epoch < gap < idle")
        if "near_horizon" in override:
            extra["PORT_NEAR_SHIFT"], extra["PORT_FAR_SHIFT"] = horizon_shifts(override)
        extra.update(PORT_EPOCH_SWITCH=override["switch_id"], PORT_EPOCH_PORT=override["egress_port"],
                     PORT_EPOCH_US=interval, PORT_GAP_RESET_US=port_gap)
    for section in ("watch_depth", "burst_depth"):
        if section not in cfg:
            continue
        w = cfg[section]
        macro = section.upper()
        if not 1 <= w["packets"] <= q["event_threshold_packets"]:
            raise ValueError(f"{section} must lie between one packet and the event threshold")
        extra[macro] = w["packets"]
        if "port_epoch" in cfg:
            extra["PORT_" + macro] = rate_threshold(
                w["packets"], w["rule"], q["event_threshold_packets"], epoch, cfg["port_epoch"]["epoch_us"]
            )
    for prefix in ("", "PORT_"):
        burst = extra.get(prefix + "BURST_DEPTH")
        if burst is not None and extra[prefix + "WATCH_DEPTH"] > burst:
            raise ValueError("WATCH depth must not exceed BURST depth")
    return {
        **extra,
        "Q_CAP": q["capacity_packets"], "Q_EVENT": q["event_threshold_packets"],
        "Q_RELEASE": q["release_threshold_packets"], "EPOCH_US": epoch,
        "EWMA_ALPHA_SHIFT": p["ewma_alpha_shift"],
        "EWMA_DELTA_SHIFT": 8 - p["ewma_alpha_shift"],
        "NEAR_SHIFT": near_shift,
        "FAR_SHIFT": far_shift,
        "RECOVERY_EPOCHS": f["recovery_epochs"], "GAP_RESET_US": gap,
        "IDLE_RESET_US": f["idle_reset_us"],
        "QUIET_MASK": s["quiet_mask"], "WATCH_MASK": s["watch_mask"],
        "MAX_SILENCE_US": t["max_silence_us"],
        "INT_PORT": pkt["int_port"], "MAX_HOPS": pkt["max_hops"],
    }


def generate(config_path, output_path):
    params = parameters(yaml.safe_load(Path(config_path).read_text()))
    content = "// Generated from validated YAML; do not edit.\n"
    content += "#ifndef PTT_GENERATED_PARAMS\n#define PTT_GENERATED_PARAMS\n"
    content += "".join(f"#define {key} {value}\n" for key, value in params.items())
    content += "#endif\n"
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content)
    return params


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/default.yaml")
    parser.add_argument("--output", type=Path, default=ROOT / "build/generated_params.p4")
    args = parser.parse_args()
    try:
        generate(args.config, args.output)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        parser.exit(1, f"Invalid configuration: {exc}\n")


if __name__ == "__main__":
    main()
