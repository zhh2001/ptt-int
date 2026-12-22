"""Replay packet arrival times from daily MAWI Samplepoint-F captures on T1."""

import argparse
import gzip
import shutil
import struct
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from itertools import accumulate, pairwise
from pathlib import Path
from typing import NamedTuple

import yaml

from analysis.compare import write_csv
from analysis.joint import selections
from analysis.window_tuning import average_runs, calibration, candidates, objectives
from control.generate_p4_params import ROOT
from experiments.budgets import build
from experiments.joint import schedule
from experiments.online import collect_complete, deploy, prepare
from experiments.stress import Traffic
from experiments.transfer import RATES

PILOT = 20230403
TUNE = (20230501, 20230502, 20230503)
TEST = tuple(range(20230601, 20230609))
RECORDS = 30_000
SEGMENTS = 18
SIZE = 256
LOAD = 1.6
LIMIT = 108
DRAIN = 260


def arrivals(stream, count=RECORDS):
    """Read classic microsecond Ethernet pcap. Keep only times in the busiest direction."""
    header = stream.read(24)
    if header[:4] != b"\xd4\xc3\xb2\xa1" or header[20:] != struct.pack("<I", 1):
        raise ValueError("expected little-endian microsecond Ethernet pcap")
    directions = defaultdict(list)
    for _ in range(count):
        sec, usec, captured, _ = struct.unpack("<4I", stream.read(16))
        packet = stream.read(captured)
        if len(packet) != captured or captured < 12:
            raise ValueError("incomplete Ethernet record")
        directions[packet[:12]].append(sec * 1_000_000 + usec)
    raw = max(directions.values(), key=len)
    times = list(accumulate(raw, max))
    return times, {
        "packets": len(times),
        "span_us": times[-1] - times[0],
        "reversals": sum(a > b for a, b in pairwise(raw)),
        "ties": sum(a == b for a, b in pairwise(times)),
        "max_correction_us": max(a - b for a, b in zip(times, raw)),
    }


def peak(offsets, factor=1.0):
    """Peak unfinished work including service, in nominal packet service intervals."""
    finish = maximum = 0.0
    for offset in offsets:
        t = factor * offset
        finish = max(finish, t) + 1
        maximum = max(maximum, finish - t)
    return maximum


def stretch(offsets):
    """Find the smallest uniform dilation that bounds the segment's ideal peak."""
    if peak(offsets) <= LIMIT:
        return 1.0
    if any(a == b for a, b in zip(offsets, offsets[LIMIT:])):
        raise ValueError("too many simultaneous arrivals for the work limit")
    low, high = 1.0, 2.0
    while peak(offsets, high) > LIMIT:
        high *= 2
    for _ in range(48):
        mid = (low + high) / 2
        if peak(offsets, mid) > LIMIT:
            low = mid
        else:
            high = mid
    return high


class Segment(NamedTuple):
    kind: str
    first_seq: int
    count: int
    original_peak: float
    dilation: float
    final_peak: float


def segments(times):
    if len(times) < SIZE * SEGMENTS or times[-1] == times[0]:
        raise ValueError("insufficient timed packets for replay")
    scale = (len(times) - 1) / ((times[-1] - times[0]) * LOAD)
    for start in range(0, SEGMENTS * SIZE, SIZE):
        offsets = [(t - times[start]) * scale for t in times[start : start + SIZE]]
        factor = stretch(offsets)
        train = Segment("mawi", start + 1, SIZE, peak(offsets), factor, peak(offsets, factor))
        yield train, [t * factor for t in offsets]


class MawiTraffic(Traffic):
    flow_count = 1

    def __init__(self, seed, rate, *, root):
        with (root / f"{seed}.txt").open() as stream:
            times = [int(line) for line in stream]
        self.trains, self.arrivals = [], []
        start = 0
        for train, offsets in segments(times):
            self.trains.append(train)
            self.arrivals.extend(((start + t) / rate, 0) for t in offsets)
            start += offsets[-1] + DRAIN


def extract(root, captures):
    stats, trains, arrivals_by_date = [], [], {}
    for date in (PILOT, *TUNE, *TEST):
        with gzip.open(captures / f"{date}1400.pcap.gz") as stream:
            times, info = arrivals(stream)
        arrivals_by_date[date] = times
        stats.append(dict(date=date, **info))
        trains.extend(dict(date=date, **s._asdict()) for s, _ in segments(times))
    root.mkdir()
    for date, times in arrivals_by_date.items():
        (root / f"{date}.txt").write_text("".join(f"{t - times[0]}\n" for t in times))
    write_csv(root / "dates.csv", stats)
    write_csv(root / "segments.csv", trains)
    shutil.copyfile(ROOT / "config/change.yaml", root / "config.yaml")
    for rate in RATES:
        (root / str(rate)).mkdir()
    build(root)


def calibrate(root):
    cfg = yaml.safe_load((root / "config.yaml").read_text())
    for rate in RATES:
        for date in TUNE:
            folder = root / str(rate) / f"calibrate-{date}"
            if (folder / "complete").is_file():
                continue
            print(rate, date, flush=True)
            collect_complete(
                folder, cfg, date, root / "pipeline", partial(MawiTraffic, root=root), rate
            )


def tuning_scores(root, workers, grid_factory=candidates):
    """Average the three calibration dates at each rate before selecting settings."""
    with ProcessPoolExecutor(workers) as pool:
        jobs = {
            (r, d): pool.submit(calibration, root, r, d, grid_factory)
            for r in RATES
            for d in TUNE
        }
        for r in RATES:
            yield from average_runs(r, [jobs[r, d].result() for d in TUNE])


def tune(root, workers):
    folder = root / "mawi"
    folder.mkdir()
    write_csv(folder / "tuning.csv", tuning_scores(root, workers))
    write_csv(folder / "plans.csv", selections(objectives(folder), shares=(50,)))
    prepare(
        root,
        root,
        traffic={"mawi": MawiTraffic},
        rates=RATES,
        plan="single-50",
        runs=schedule({"mawi": TEST}),
        grid_factory=candidates,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    stages = parser.add_mutually_exclusive_group(required=True)
    stages.add_argument("--extract", type=Path, metavar="CAPTURE_DIR")
    stages.add_argument("--calibrate", action="store_true")
    stages.add_argument("--tune", action="store_true")
    stages.add_argument("--test", action="store_true")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.extract:
        extract(root, args.extract)
    elif args.calibrate:
        calibrate(root)
    elif args.tune:
        tune(root, args.workers)
    else:
        deploy(root, traffic={"mawi": partial(MawiTraffic, root=root)})


if __name__ == "__main__":
    main()
