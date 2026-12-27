from collections import Counter
from hashlib import sha256
from math import nan
from pathlib import Path
from unittest import TestCase

from effects import change, read, verify
from sample import CASES, labels, plan, size
from summary import report


HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"


class CreditChecks(TestCase):
    def setUp(self):
        self.rows = list(read([RAW / "socket.jsonl.gz"]))

    def test_archives(self):
        manifest = (HERE / "raw.sha256").read_text().splitlines()
        self.assertEqual(len(manifest), len(CASES))
        for line in manifest:
            digest, name = line.split()
            self.assertEqual(sha256((HERE / name).read_bytes()).hexdigest(), digest)
        csv, totals = report(RAW)
        self.assertEqual(totals, (4096, 4200128000, 6, 4570, 935387))
        self.assertEqual(csv.encode(), (HERE / "summary.csv").read_bytes())

    def test_position_counts(self):
        for group in CASES:
            blocks, widths = size(group)
            positions = Counter((case, n, arm, pos)
                                for _, case, n, pos, arm in plan(group, 0, blocks, widths))
            self.assertEqual(len(positions), len(CASES[group]) * len(widths) * 16)
            self.assertEqual(set(positions.values()), {blocks // 4})

    def test_wrong_order(self):
        self.rows[4], self.rows[5] = self.rows[5], self.rows[4]
        self.assertRaisesRegex(ValueError, "order", verify, self.rows, "socket")

    def test_duplicate_and_shortened(self):
        for bad in [self.rows[:-4], self.rows + self.rows[:4]]:
            self.assertRaises(ValueError, verify, bad, "socket")

    def test_single_field_edits(self):
        for name, value, reason in (
            ("source", "f" * 40, "source"),
            ("binary_sha256", "2" * 64, "binary"),
            ("ops", 1, "count"),
            ("secondary", 1, "count"),
            ("event_interval", 1, "probe settings"),
            ("workers", [[0] * 10] * self.rows[-1]["n"], "worker records"),
            ("host_ticks", 0, "guest"),
            ("sys", nan, "process counters"),
            ("cpu_ns", 0, "timing"),
            ("ns", [10, 5, 15, 25], "latency"),
            ("p95_ns", 0, "p95"),
            ("lanes", [5], "lane completion"),
        ):
            with self.subTest(name=name):
                bad = self.rows[:-1] + [dict(self.rows[-1], **{name: value})]
                self.assertRaisesRegex(ValueError, reason, verify, bad, "socket")

    def test_cross_group_drift(self):
        self.assertRaisesRegex(ValueError, "binary", verify, self.rows, "socket", {"move": "a" * 64})

    def test_identical_programs(self):
        first, other = labels("socket")[:2]
        digest = next(r["binary_sha256"] for r in self.rows if r["variant"] == first)
        for row in self.rows:
            if row["variant"] == other:
                row["binary_sha256"] = digest
        self.assertRaisesRegex(ValueError, "same program", verify, self.rows, "socket")

    def test_paired_ratio_and_zero(self):
        self.assertEqual(change([2, 8, 6], [1, 4, 6])["pct"], -50)
        row = change([0, 1], [5, 1])
        self.assertEqual((row["pct"], row["higher"], row["lower"]), ("", 1, 0))
