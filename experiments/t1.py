"""Exercise the two-switch PTT-INT path with one rate-limited egress."""

import argparse
import csv
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import yaml
from p4net import Network
from p4net.topo import Topology
from pyroute2 import netns

from collector.parse_pcap import parse_pcap_to_csv
from collector.ptt_headers import decode_ptt
from control.configure_queues import configure_queues
from control.configure_switch import configure_switch_id
from experiments.queue_trace import write_queue_trace

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
APP_PORT = 9000
QUEUE_PPS = 100


def topology():
    topo = Topology()
    h1 = topo.add_host("t1h1", ip="10.0.0.1/24", mac="02:00:00:00:00:01")
    h2 = topo.add_host("t1h2", ip="10.0.0.2/24", mac="02:00:00:00:00:02")
    s1 = topo.add_switch("t1s1", device_id=1)
    s2 = topo.add_switch("t1s2", device_id=2)
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(s1, s2, port_a=2, port_b=1)
    topo.add_link(s2, h2, port_a=2)
    return topo


def configure_path(net, capacity, queue_pps, pipeline=BUILD):
    p4info = pipeline / "ptt_int.p4info.txtpb"
    source, sink = net.host("t1h1"), net.host("t1h2")
    for host, peer in ((source, sink), (sink, source)):
        host.exec(
            [
                "ip",
                "neigh",
                "replace",
                peer.primary_ip,
                "lladdr",
                peer.descriptor.mac,
                "dev",
                next(iter(host.interfaces)),
                "nud",
                "permanent",
            ]
        )
    # BMv2 sees frames before virtual NIC checksum offload completes.
    source.exec(["ethtool", "-K", next(iter(source.interfaces)), "tx", "off"])
    for name in ("t1s1", "t1s2"):
        sw = net.switch(name).bmv2
        ctl = [BUILD / "bin/p4ctl", "--addr", sw.grpc_address, "--device-id", str(sw.device_id)]
        subprocess.run(
            [*ctl, "pipeline", "set", "--p4info", p4info, "--config", pipeline / "ptt_int.json"],
            check=True,
            timeout=20,
        )
        for port, host in enumerate((source, sink), start=1):
            subprocess.run(
                [
                    *ctl,
                    "table",
                    "insert",
                    "--p4info",
                    p4info,
                    "--table",
                    "PttIngress.ipv4_lpm",
                    "--match",
                    f"hdr.ipv4.dstAddr={host.primary_ip}/32",
                    "--action",
                    "PttIngress.forward",
                    "--param",
                    f"port={port}",
                ],
                check=True,
                timeout=10,
            )
        configure_switch_id(sw.thrift_port, sw.device_id)
        configure_queues(sw.thrift_port, capacity, 0)
    configure_queues(net.switch("t1s2").bmv2.thrift_port, capacity, queue_pps, [2])
    if not source.ping(sink):
        raise RuntimeError("T1 bidirectional forwarding check failed")


def udp_socket(host):
    return netns.create_socket(host.namespace.name, socket_type=socket.SOCK_DGRAM, flags=0)


@contextmanager
def capture(source, sink, path, packets, *, service_pps=QUEUE_PPS):
    command = [
        "tcpdump",
        "-n",
        "-U",
        "-i",
        next(iter(sink.interfaces)),
        "-w",
        "-",
        "-c",
        str(packets),
        "udp",
        "and",
        "src",
        "host",
        source.primary_ip,
    ]
    with path.open("xb") as output, sink.popen(command, stdout=output) as proc:
        # With -U, tcpdump flushes the pcap header once capture is ready.
        deadline = time.monotonic() + 5
        while path.stat().st_size == 0:
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("receiver capture failed to start")
            time.sleep(0.01)
        yield
        if proc.wait(timeout=packets / service_pps + 5):
            raise RuntimeError("receiver capture failed")


def send_probes(net, path, int_port, count):
    source, sink = net.host("t1h1"), net.host("t1h2")
    # Keep both UDP ports open until tcpdump has seen the entire train.
    with (
        udp_socket(source) as tx,
        udp_socket(sink) as plain,
        udp_socket(sink) as reports,
        capture(source, sink, path, count + 2),
    ):
        plain.bind((sink.primary_ip, APP_PORT))
        reports.bind((sink.primary_ip, int_port))
        reports.settimeout(3)
        plain.settimeout(3)
        dst = (sink.primary_ip, APP_PORT)
        tx.sendto(b"two hops", dst)
        shim, hops, data = decode_ptt(reports.recv(2048))
        if (
            shim.original_udp_dport != APP_PORT
            or data != b"two hops"
            or [(h.switch_id, h.egress_port) for h in hops] != [(2, 2), (1, 2)]
        ):
            raise RuntimeError("expected an intact first probe with s2 and s1 records")
        tx.sendto(b"plain", dst)
        if plain.recv(2048) != b"plain":
            raise RuntimeError("plain UDP probe changed")
        # A train small enough to fit in the queue, but faster than its service rate.
        for seq in range(count):
            tx.sendto(seq.to_bytes(4, "big") + bytes(256), dst)
            time.sleep(0.001)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe", action="store_true", help="trace each eligible dequeue")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    out = args.output.resolve()
    print(f"T1 output: {out}", flush=True)
    config = yaml.safe_load((ROOT / "config/default.yaml").read_text())
    queue, packet = config["queue"], config["packet"]
    capacity = queue["capacity_packets"]
    pcap, samples = out / "receiver.pcap", out / "telemetry.csv"
    pipeline = BUILD / "observe" if args.observe else BUILD
    with Network(topology(), external_controller=True, log_dir=out) as net:
        configure_path(net, capacity, QUEUE_PPS, pipeline)
        logs = [sw.log_file for sw in net.switches.values()]
        send_probes(net, pcap, packet["int_port"], capacity)
    if args.observe:
        counts = write_queue_trace(logs, out / "queue_trace.csv")
        if counts != {(1, 2): capacity + 2, (2, 2): capacity + 2}:
            raise RuntimeError(f"incomplete T1 queue trace: {counts}")
        print(f"Queue trace: {sum(counts.values())} eligible dequeues")
    total, selected = parse_pcap_to_csv(pcap, samples, packet["int_port"], packet["max_hops"])
    with samples.open() as stream:
        rows = list(csv.DictReader(stream))
    depths = [
        int(row["qdepth"])
        for row in rows
        if row["switch_id"] == "2" and row["egress_port"] == "2" and row["state"] == "BURST"
    ]
    if total != capacity + 2 or max(depths, default=-1) < queue["event_threshold_packets"]:
        raise RuntimeError("missing packets or no above-threshold BURST at t1s2 port 2")
    print(
        f"T1 passed: {total} UDP packets, {selected} with PTT, {len(rows)} hop records, "
        f"peak reported BURST depth {max(depths)} packets at t1s2 port 2"
    )


if __name__ == "__main__":
    main()
