import csv
import tempfile
import unittest
from pathlib import Path

from experiments.queue_trace import read_queue_log, write_queue_trace


class QueueTraceTests(unittest.TestCase):
    def test_export_preserves_unsampled_dequeues_and_local_clocks(self):
        with tempfile.TemporaryDirectory() as d:
            first, second, output = (Path(d) / name for name in ("s1.log", "s2.log", "queue.csv"))
            first.write_text(
                "Starting Thrift server\n"
                "[bmv2] [I] PTT_QUEUE 1,2,1,4294967300,0,0,0,0,1,1,120,20\n"
                "[bmv2] [I] PTT_QUEUE 1,2,2,4294967300,100,0,0,0,0,0,100,0\n"
            )
            second.write_text(
                "[bmv2] [I] PTT_QUEUE 2,2,1,17,0,0,0,0,1,1,132,32\n"
                "[bmv2] [I] PTT_QUEUE 2,2,2,5017,40,1,2560,1,0,0,100,0\n"
            )
            counts = write_queue_trace([first, second], output)
            self.assertEqual(counts, {(1, 2): 2, (2, 2): 2})
            with output.open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(
                [r["egress_ts_us"] for r in rows], ["4294967300", "4294967300", "17", "5017"]
            )
            self.assertEqual([r["state"] for r in rows], ["QUIET", "QUIET", "QUIET", "WATCH"])
            self.assertEqual([r["inserted"] for r in rows], ["1", "0", "1", "0"])
            self.assertEqual(rows[1]["qdepth"], "100")
            self.assertEqual(rows[2]["ptt_bytes"], "32")

    def test_truncated_record_identifies_the_log_line(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "switch.log"
            log.write_text("startup\n[bmv2] PTT_QUEUE 2,2,1,42\n")
            with self.assertRaisesRegex(ValueError, "switch.log:2"):
                list(read_queue_log(log))
