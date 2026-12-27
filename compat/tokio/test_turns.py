import itertools
from pathlib import Path
import unittest

import turns


class TurnChecks(unittest.TestCase):
    def test_plan_uses_every_order(self):
        jobs = list(turns.plan())
        self.assertEqual(len(jobs), 144)
        for case in turns.CASES:
            orders = [tuple(v for i, _, name, v in jobs if name == case and i == rep)
                      for rep in range(6)]
            self.assertEqual(set(orders), set(itertools.permutations(turns.ARMS)))

    def test_error_column_does_not_change_syscall_count(self):
        text = " 50.0  0.000  0   8   2  epoll_wait\n 25.0  0.000  0  11  write\n"
        self.assertEqual(turns.parse_calls(text), [8, 0, 0, 0, 11, 0, 0])
        for bad in ("", text + text, "50 0.00 3 1 write"):
            with self.assertRaises(ValueError):
                turns.parse_calls(bad)

    def test_no_compatibility_difference_can_be_hidden_by_total(self):
        for study in ("turns", "reactor"):
            source = Path(__file__).parent / "results" / study / "tests.jsonl.gz"
            rows = list(turns.read(source))
            self.assertEqual(turns.compare_tests(rows), {"ok": 1543, "FAILED": 12, "timeout": 2})
        with self.assertRaises(ValueError):
            turns.compare_tests(rows[:-1])
        cells = next(r["cases"] for r in rows if r["target"] == "join_handle_panic")
        success, failure = (next(k for k, v in cells.items() if v == code)
                            for code in ("ok", "FAILED"))
        cells[success], cells[failure] = cells[failure], cells[success]
        with self.assertRaisesRegex(ValueError, "different result"):
            turns.compare_tests(rows)
