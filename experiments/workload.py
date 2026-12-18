"""Generate paired T1 traces with slow growth, fast growth and near misses."""

import argparse
import csv
import os
import random
import time
from contextlib import ExitStack
from pathlib import Path
from typing import NamedTuple

import yaml

from control.generate_p4_params import ROOT

SERVICE_PPS = 1000
TUNE_SEEDS = (11, 12, 13)
TEST_SEEDS = tuple(range(21, 29))
CHANGE_TUNE_SEEDS = (31, 32, 33)
CHANGE_TEST_SEEDS = tuple(range(41, 49))


class Train(NamedTuple):
    kind: str
    first_seq: int
    count: int
    rate_pps: int


def schedule(seed):
    """Match the offered rates in each buildup and its shorter near miss."""
    rng = random.Random(seed)
    trains = []
    for _ in range(2):
        for kind, rate in (("slow", rng.randint(1300, 1500)), ("fast", rng.randint(2800, 3800))):
            # Fluid estimate of the packet count needed to build the target backlog.
            for label, target in (
                (kind, rng.randint(107, 112)),
                (kind + "-miss", rng.randint(81, 91)),
            ):
                count = round(target * rate / (rate - SERVICE_PPS))
                trains.append((label, count, rate))
    rng.shuffle(trains)
    seq = 1
    for kind, count, rate in trains:
        yield Train(kind, seq, count, rate)
        seq += count


def send(tx, dst, trains):
    for train in trains:
        start = time.monotonic()
        for index in range(train.count):
            delay = start + index / train.rate_pps - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            tx.sendto((train.first_seq + index).to_bytes(4, "big") + bytes(256), dst)
        # Allow the backlog to drain and the next train to start on an idle port.
        time.sleep(0.26)


def collect(directory, cfg, seed, pipeline=None, *, traffic=None, service_pps=SERVICE_PPS):
    from p4net import Network

    from collector.parse_pcap import parse_pcap_to_csv
    from experiments.queue_trace import write_queue_trace
    from experiments.t1 import (
        APP_PORT,
        BUILD,
        capture,
        configure_path,
        topology,
        udp_socket,
    )

    directory.mkdir()
    # Keep seed directories removable by the user who created the run.
    if os.geteuid() == 0:
        owner = directory.parent.stat()
        os.chown(directory, owner.st_uid, owner.st_gid)
    trains = list(schedule(seed)) if traffic is None else traffic.trains
    count = sum(t.count for t in trains)
    with (directory / "trains.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(trains[0]._fields)
        writer.writerows(trains)
    packet = cfg["packet"]
    pcap = directory / "receiver.pcap"
    with Network(topology(), external_controller=True, log_dir=directory) as net:
        pipeline = pipeline or BUILD / ("change" if "change" in cfg else "observe")
        configure_path(net, cfg["queue"]["capacity_packets"], service_pps, pipeline)
        logs = [sw.log_file for sw in net.switches.values()]
        source, sink = net.host("t1h1"), net.host("t1h2")
        with (
            ExitStack() as senders,
            udp_socket(sink) as plain,
            udp_socket(sink) as reports,
            capture(source, sink, pcap, count, service_pps=service_pps),
        ):
            plain.bind((sink.primary_ip, APP_PORT))
            reports.bind((sink.primary_ip, packet["int_port"]))
            dst = (sink.primary_ip, APP_PORT)
            if traffic is None:
                send(senders.enter_context(udp_socket(source)), dst, trains)
            else:
                sockets = [
                    senders.enter_context(udp_socket(source)) for _ in range(traffic.flow_count)
                ]
                traffic.send(sockets, dst)
    counts = write_queue_trace(logs, directory / "queue_trace.csv")
    total, sampled = parse_pcap_to_csv(
        pcap, directory / "telemetry.csv", packet["int_port"], packet["max_hops"]
    )
    if counts != {(1, 2): count, (2, 2): count} or total != count:
        raise RuntimeError(
            f"T1 requires lossless delivery: sent {count}, dequeues {counts}, received {total}"
        )
    print(f"{directory.name}: {total} datagrams, {sampled} with PTT", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--change", action="store_true", help="collect the change sampler ablation")
    args = parser.parse_args()
    out = args.output.resolve()
    config = "change.yaml" if args.change else "default.yaml"
    text = (ROOT / "config" / config).read_text()
    cfg = yaml.safe_load(text)
    with (out / "config.yaml").open("x") as stream:
        stream.write(text)
    tune, test = (CHANGE_TUNE_SEEDS, CHANGE_TEST_SEEDS) if args.change else (TUNE_SEEDS, TEST_SEEDS)
    for split, seeds in (("tune", tune), ("test", test)):
        for seed in seeds:
            collect(out / f"{split}-{seed}", cfg, seed)


if __name__ == "__main__":
    main()
