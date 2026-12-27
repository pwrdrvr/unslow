"""Use the retained data to check both replay and rejection of damaged runs."""
import csv
from itertools import permutations
import unittest
from unittest.mock import patch

import audit_runs as audit
import waves

INTEL = audit.HERE / "results" / "intel"
PILOT = audit.HERE / "results" / "pilot" / "waves.csv"


class Platform(unittest.TestCase):
    def test_complete(self):
        for host in audit.PUBLISHED:
            with self.subTest(host=host):
                folder = audit.HERE / "results" / host
                rows = list(audit.analyze(folder, host, "summary"))
                self.assertEqual(len(rows), 6)
                self.assertEqual({s["placement"] for s in rows}, {"open", "pinned"})
                for s in rows:
                    self.assertEqual(s["win"] + s["other"] + s["loss"], 21)
                    self.assertLessEqual(s["stable_wins"], s["win"])
                    self.assertLessEqual(s["unanimous"], s["win"])
                    self.assertLessEqual(s["win"], s["favorable"])

    def test_complete_order_removed(self):
        truncated = audit.read(INTEL / "all.csv")[:-63]
        with patch.object(audit, "read", return_value=truncated):
            with self.assertRaisesRegex(ValueError, "trial count"):
                audit.matrix(INTEL, "open")

    def test_valid_rows_but_reordered(self):
        rows = audit.read(INTEL / "all.csv")
        rows[:3], rows[3:6] = rows[3:6], rows[:3]
        with patch.object(audit, "read", return_value=rows):
            with self.assertRaisesRegex(ValueError, "process order"):
                audit.matrix(INTEL, "open")

    def test_second_smt_thread(self):
        path = INTEL / "affinity.txt"
        original = path.read_text()
        other = original.replace("1 0\n", "1 16\n")
        self.assertNotEqual(original, other)
        read = type(path).read_text
        with patch.object(type(path), "read_text", lambda p: other if p == path else read(p)):
            with self.assertRaisesRegex(ValueError, "first hardware thread"):
                audit.topology("intel", INTEL)

    def test_different_processor(self):
        with self.assertRaisesRegex(ValueError, "architecture"):
            audit.topology("arm", INTEL)

    def test_incorrect_switch_count(self):
        row = audit.read(INTEL / "all.csv")[0]
        row["involuntary"] = str(1 + int(row["involuntary"]))
        with self.assertRaisesRegex(ValueError, "switch total"):
            audit.check_usage(row)

    def test_rescue_cannot_exceed_rounds(self):
        rows = audit.read(INTEL / "rescue.csv")
        rows[0]["before_fuse"] = "101"
        with patch.object(audit, "read", return_value=rows):
            with self.assertRaisesRegex(ValueError, "impossible rescue"):
                audit.controls(INTEL)

    def test_static_symbol_must_be_unique(self):
        rows = audit.read(INTEL / "native.csv")
        with patch.object(audit, "read", return_value=rows + rows[:1]):
            with self.assertRaisesRegex(ValueError, "multiple bodies"):
                list(audit.assembly(INTEL))


class Widths(unittest.TestCase):
    def test_full_replay(self):
        cells = waves.read(PILOT)
        self.assertEqual(len(cells), 72)
        self.assertEqual(sum(map(len, cells.values())), 432)

    def test_order_balanced_per_width(self):
        orders = {}
        for trial, pos, variant, cpus, width in waves.plan():
            arms = orders.setdefault((cpus, width), [[] for _ in range(6)])[trial]
            self.assertEqual(pos, len(arms))
            arms.append(variant)
        self.assertEqual(set(orders), set(waves.CELLS))
        for group in orders.values():
            self.assertCountEqual(map(tuple, group), permutations(waves.ARMS))

    def test_corrupted(self):
        with PILOT.open() as f:
            row = next(csv.DictReader(f))
        spec = next(waves.plan())
        for key, bad in [("mask", row["mask"] + ",0"), ("checksum", "0"),
                         ("cross_edges", "1"), ("width", "7"), ("workers", "0"),
                         ("polls", "100000"), ("variant", "half"), ("jobs_sec", "1"),
                         ("cores", "0"), ("steal_ticks", "999999")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                waves.validate(dict(row, **{key: bad}), spec)


if __name__ == "__main__":
    unittest.main()
