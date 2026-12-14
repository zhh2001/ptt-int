"""Export per-port dequeue observations from an instrumented BMv2 run."""

import csv
from collections import Counter
from typing import NamedTuple

from collector.ptt_headers import parse_state_name


class Observation(NamedTuple):
    switch_id: int
    egress_port: int
    port_seq: int
    egress_ts_us: int
    qdepth: int
    normal_epoch: int
    trend_q8: int
    state: int
    selected: int
    inserted: int
    ipv4_bytes: int
    ptt_bytes: int


def read_queue_log(path):
    """Keep the per-switch log order, including packets with identical timestamps."""
    with path.open() as stream:
        for number, line in enumerate(stream, 1):
            _, marker, body = line.partition("PTT_QUEUE ")
            if marker:
                try:
                    yield Observation(*map(int, body.split(",")))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{path}:{number}: malformed PTT_QUEUE record") from exc


def write_queue_trace(logs, output):
    """Stream all eligible packets to CSV without consulting receiver samples."""
    counts = Counter()
    with output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=Observation._fields)
        writer.writeheader()
        for log in logs:
            for obs in read_queue_log(log):
                counts[obs.switch_id, obs.egress_port] += 1
                row = obs._asdict()
                row["state"] = parse_state_name(obs.state)
                writer.writerow(row)
    return counts
