"""Sensitivity and corruption checks for the unforced client study."""
from collections import Counter
from copy import deepcopy
import csv
import gzip
import json
from itertools import groupby, permutations
import unittest

import study


def records(name="multiple"):
    with gzip.open(study.HERE / (name + ".jsonl.gz"), "rt") as f:
        return list(map(json.loads, f))


class Study(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = records()

    def test_archive_summary(self):
        actual = []
        for name in study.STUDIES:
            actual.extend(study.report(name, study.load(name)))
        self.assertEqual(sum(r["launches"] for r in actual), 5292)
        with (study.HERE / "summary.csv").open() as f:
            self.assertEqual(list(csv.DictReader(f)), [
                {k: str(v) for k, v in row.items()} for row in actual
            ])

    def test_all_rotations_per_cell(self):
        for name in study.STUDIES:
            found = Counter()
            for _, g in groupby(study.plan(name), key=lambda s: (s[0], *s[2:5])):
                block = list(g)
                cell = tuple(block[0][2:5])
                self.assertEqual([s[1] for s in block], list(range(len(block))))
                found[cell, tuple(s[-1] for s in block)] += 1
            for cell in study.CASES:
                values = {order: v for (key, order), v in found.items() if key == cell}
                if name == "long" and cell[-1] == "unslow4":
                    self.assertFalse(values)
                    continue
                arms = (50, 500, 20_000) if name == "threshold" else (
                    (0, 1) if name in ("idle", "directed") else (0, 1, 2)
                )
                self.assertEqual(set(values), set(permutations(arms)))
                self.assertEqual(len(set(values.values())), 1)

    def test_physical_workers_fold_into_owner(self):
        data = {"step": [0, 0, "chain", 2], "workers": [[x] for x in (1, 2, 2, 1, 3, 0, 0, 3)]}
        self.assertEqual(study.polls(data), [6, 6])
        self.assertEqual(study.peak(data), 1)
        data["workers"] = [[x] for x in (15, 1, 8, 8)]
        data["step"][3] = 4
        self.assertEqual(study.peak(data), 1.875)

    def test_exact_length(self):
        for bad in (self.rows[:-1], self.rows + [self.rows[0]]):
            with self.assertRaises(ValueError):
                study.collect("multiple", bad)

    def test_order_and_affinity(self):
        row = deepcopy(self.rows[0])
        with self.assertRaises(ValueError):
            study.check("multiple", self.rows[1]["step"], row)
        row["mask"] = "0"
        with self.assertRaises(ValueError):
            study.check("multiple", row["step"], row)

    def test_worker_counters(self):
        for change in ("missing", "polls", "busy"):
            row = deepcopy(self.rows[0])
            if change == "missing":
                row["workers"].pop()
            elif change == "polls":
                row["workers"][0][0] += 1
            else:
                row["workers"][0][1] = -1
            with self.assertRaises(ValueError):
                study.check("multiple", row["step"], row)

    def test_switch_sum_and_steal(self):
        for key in ("switches", "steal_ticks"):
            row = deepcopy(self.rows[0])
            row["row"][key] = 10**12
            with self.assertRaises(ValueError):
                study.check("multiple", row["step"], row)

    def test_recovered_is_a_subset(self):
        row = deepcopy(self.rows[0])
        row["recovered"] = int(row["row"]["overload_moves"]) + 1
        with self.assertRaisesRegex(ValueError, "recovered subset"):
            study.check("multiple", row["step"], row)

    def test_disabled_cannot_recover(self):
        row = deepcopy(next(d for d in self.rows if d["recovered"]))
        row["step"][-1] = 0
        with self.assertRaisesRegex(ValueError, "disabled policy"):
            study.check("multiple", row["step"], row)

    def test_long_uses_eight_times_the_work(self):
        row = records("long")[0]
        self.assertEqual(int(row["row"]["jobs"]), 8 * study.bench.PROFILES[row["step"][2]][1])
        row["row"]["checksum"] = "1"
        with self.assertRaisesRegex(ValueError, "long checksum"):
            study.check("long", row["step"], row)


if __name__ == "__main__":
    unittest.main()
