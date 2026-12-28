"""Check the offline path against the published deployment and replay estimates."""

import csv
import tempfile
import unittest
from pathlib import Path

from analysis.reproduce import DATA, metrics, read_pairs


class ReproductionTests(unittest.TestCase):
    def test_deployment_and_sharing_are_scored_on_different_histories(self):
        deployed = read_pairs(DATA / "pairs.csv")
        shared = read_pairs(DATA / "sharing-pairs.csv")
        self.assertEqual(len(deployed), 72)
        self.assertEqual(len(shared), 72)
        prediction, depth = (metrics(deployed, f)[0] for f in ("prompt", "instant"))
        self.assertAlmostEqual(prediction, 0.28731233)
        self.assertAlmostEqual(depth, 0.29511370)
        p, d = (metrics(shared, f, replay=True) for f in ("prompt", "instant"))
        self.assertAlmostEqual(d[1] - p[1], -0.02923223)
        self.assertAlmostEqual(d[2] - p[2], 0.03891764)
        self.assertAlmostEqual(d[0] - p[0], (d[1] - p[1]) + (d[2] - p[2]))

    def test_duplicate_pair_cannot_replace_a_rate(self):
        rows = read_pairs(DATA / "pairs.csv")
        rows[0] = rows[1]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pairs.csv"
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=rows[0])
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaises(ValueError):
                read_pairs(path)
