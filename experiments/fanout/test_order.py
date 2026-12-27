"""Offline tests for the diagnostic and reconstruction of the tail."""
import collections
from pathlib import Path
import unittest

import run
import stage


class OrderTests(unittest.TestCase):
    def test_every_order(self):
        rows = list(run.plan())
        self.assertEqual(len(rows), 288)
        for mode in ("order", "compare"):
            for aff in ("pinned", "open"):
                for width in map(str, run.WIDTHS):
                    cells = [r for r in rows if (r["affinity"], r["mode"], r["width"]) ==
                             (aff, mode, width)]
                    orders = [tuple(r["engine"] for r in cells[b:b+3]) for b in range(0, 18, 3)]
                    self.assertEqual(len(set(orders)), 6)
                    self.assertEqual(set(collections.Counter(
                        (r["engine"], r["position"]) for r in cells).values()), {2})

    def test_aliases(self):
        path = Path(__file__).resolve().parents[2] / "examples"
        source = (path / "compare.rs").read_text()
        body = (path / "shared/work.rs").read_text()
        edited, timed = stage.instrument(source, body)
        self.assertEqual(edited.count('include!("shared/order_run.rs")'), 2)
        self.assertIn("compute(i, s.rounds)", timed)
        self.assertIn("for (start, child) in children.drain(..)", timed)
        self.assertIn("let observed = Instant::now();", timed)
        with self.assertRaises(ValueError):
            stage.instrument(source, timed)
        with self.assertRaises(ValueError):
            stage.instrument(edited, body)

    def setUp(self):
        self.header = "client,wave,slot,issued_ns,entered_ns,finished_ns,observed_ns,earlier_ns"
        self.rows = ["0,2,0,10,200,210,220,0", "0,2,1,18,44,52,225,158",
                     "0,2,2,25,48,140,228,70"]
        self.summary = dict(tail_n=3, seen_max=210, seen_999=203, wall_ns=300, finish_half=2,
                            earlier_half=1)

    def inspect(self):
        return run.inspect_tail({"width": 9}, self.summary, [self.header, *self.rows])

    def test_tail(self):
        self.assertEqual(len(self.inspect()), 3)
        self.rows[1] = "0,2,1,18,44,52,225,70"
        with self.assertRaises(ValueError):
            self.inspect()

    def test_first_child_has_no_head_of_line_wait(self):
        self.rows[0] = "0,2,0,10,200,210,220,1"
        with self.assertRaises(ValueError):
            self.inspect()

    def test_retained_witness(self):
        rows = self.inspect()
        self.assertEqual(run.witnesses(rows), (1, 1))
        self.assertEqual(run.witnesses(rows[1:]), (1, 0))
        rows[1]["earlier_ns"] = "157"
        with self.assertRaisesRegex(ValueError, "contradictory"):
            run.witnesses(rows)

    def test_identity(self):
        self.rows[1] = "0,2,9,18,44,52,225,158"
        with self.assertRaises(ValueError):
            self.inspect()
        self.rows[1] = self.rows[0]
        with self.assertRaises(ValueError):
            self.inspect()

    def test_tail_order(self):
        self.rows.reverse()
        with self.assertRaises(ValueError):
            self.inspect()
        self.rows.reverse()
        self.rows[1] = "0,2,1,18,44,43,225,158"
        with self.assertRaises(ValueError):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
