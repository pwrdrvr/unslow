"""The clean-build screen and the repeat with a duplicate baseline."""
from collections import Counter
import csv
import gzip
from itertools import groupby, permutations
import unittest

import compare
from study import HERE


def read(name):
    with gzip.open(HERE / (name + ".csv.gz"), "rt") as stream:
        return list(csv.DictReader(stream))


class Builds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pairs = read("pairs")
        cls.triples = read("triples")

    def test_complete_replay(self):
        for rows, mode, count, name in (
            (self.pairs, False, 1008, "primary"),
            (self.triples, True, 1188, "controls"),
        ):
            self.assertEqual(len(rows), count)
            groups = compare.replay(rows, mode)
            with (HERE / (name + ".csv")).open() as f:
                self.assertEqual(list(csv.DictReader(f)), [
                    {k: str(v) for k, v in row.items()} for row in compare.compare(groups)
                ])

    def test_equal_positions_in_every_cell(self):
        for mode in (False, True):
            orders = Counter()
            for (_, cell), steps in groupby(compare.plan(mode), key=lambda x: x[:2]):
                labels = tuple(label for _, _, label in steps)
                orders[cell, labels] += 1
            grid = compare.REPEAT + compare.LONG if mode else compare.PRIMARY
            for cell in grid:
                per_order = 3 if cell in compare.LONG else 6
                arms = ("base", "candidate", "copy") if mode else ("base", "candidate")
                self.assertEqual({p: n for (k, p), n in orders.items() if k == cell},
                                 {p: per_order for p in permutations(arms)})

    def test_truncated_duplicate_and_transposed(self):
        for rows, mode in ((self.pairs, False), (self.triples, True)):
            for corrupt in (rows[:-1], [*rows, rows[0]], [rows[1], rows[0], *rows[2:]]):
                with self.assertRaises(ValueError):
                    compare.replay(corrupt, mode)

    def test_long_oracle(self):
        step, row = next((s, r) for s, r in zip(compare.plan(True), self.triples)
                         if s[1][-1] == 8)
        for key in ("scale", "checksum", "jobs", "workers", "spawns", "host_ticks"):
            with self.assertRaises(ValueError):
                compare.check(step, {**row, key: "0"})

    def test_distinguish_two_summaries(self):
        def point(trial, n):
            return dict.fromkeys(("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns",
                                  "switches"), n) | dict(trial=trial, stall_moves=0, steal_ticks=0)

        arms = dict(base=[point(0, 100), point(1, 1), point(2, 1)],
                    candidate=[point(0, 200), point(1, 1), point(2, 1)])
        row, = compare.compare({compare.PRIMARY[0]: arms})
        self.assertEqual(row["median_wall_ns"], 1)
        self.assertEqual(row["sum_wall_ns"], round(202 / 102, 5))
        arms["candidate"][1]["trial"] = 2
        with self.assertRaisesRegex(ValueError, "block alignment"):
            list(compare.compare({compare.PRIMARY[0]: arms}))

    def test_trace_arguments_and_counters(self):
        def identity(row):
            return tuple(row[k] for k in ("profile", "engine", "case", "budget",
                                           "jobs", "clients", "width", "rounds", "checksum"))

        expected = [identity(r) for r in self.pairs if r["profile"] in ("chain", "compute", "yield")
                    and r["budget"] in ("4", "8") and r["trial"] == "1" and r["build"] == "base"]
        self.assertEqual(len(expected), 12)
        for arm in ("before", "after"):
            with (HERE / (arm + "-calls.csv")).open() as f:
                traces = list(csv.DictReader(f))
            self.assertEqual(list(map(identity, traces)), expected)
            for r in traces:
                parts = [int(r[k]) for k in ("futex", "sched_yield", "clock_gettime", "epoll_wait")]
                self.assertGreaterEqual(min(parts), 0)
                self.assertLessEqual(sum(parts), int(r["total"]))


if __name__ == "__main__":
    unittest.main()
