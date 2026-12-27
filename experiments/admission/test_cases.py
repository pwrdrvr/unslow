"""History, work, sampling and schedule checks without a Rust toolchain."""
import csv
from collections import Counter
from itertools import permutations
from pathlib import Path
import unittest

import cases


class Submissions(unittest.TestCase):
    def test_permutations(self):
        for study in (1, 2, 4):
            trials = list(cases.plan(study))
            specs, repeat = cases.settings(study)
            self.assertEqual(repeat, 6)
            for spec in specs:
                orders = [[] for _ in range(repeat)]
                for row in trials:
                    k = tuple(int(row[field]) for field in ("workers", "width", "waves", "rounds"))
                    if k == spec:
                        orders[int(row["block"])].append(row["engine"])
                self.assertEqual(Counter(map(tuple, orders)), Counter(permutations(cases.POLICIES[study])))

    def test_four_way_position_and_predecessor(self):
        rows = list(cases.plan(3))
        for cell in cases.INDEX:
            trials = [[] for _ in range(8)]
            for row in rows:
                if cell == tuple(int(row[k]) for k in ("workers", "width", "waves", "rounds")):
                    trials[int(row["block"])].append(row["engine"])
            for position in zip(*trials, strict=True):
                self.assertEqual(Counter(position), Counter(cases.POLICIES[3]*2))
            edges = Counter(pair for arm in trials for pair in zip(arm, arm[1:]))
            self.assertEqual(edges, Counter({p: 2 for p in permutations(cases.POLICIES[3], 2)}))

    def test_whole_series_and_historical_checksums(self):
        totals = []
        sums = {}
        for series, name in enumerate(("requests", "boundaries", "growth", "index")):
            file = Path(__file__).parent / "results" / (name + ".csv")
            with file.open() as f:
                rows = list(csv.DictReader(f))
            totals.append(len(rows))
            for row, job in zip(rows, cases.plan(series), strict=True):
                cases.validate(row, job, sums)
        self.assertEqual(totals, [576, 630, 630, 640])

    def test_reject_incomplete_or_changed_input(self):
        with (Path(__file__).parent / "results/growth.csv").open() as f:
            row = next(csv.DictReader(f))
        job = next(cases.plan(2))
        sums = {}
        cases.validate(row, job, sums)
        for name in ("jobs", "width", "checksum", "polls", "spawns", "position", "p99_ns"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                cases.validate(dict(row, **{name: "-1"}), job, sums)


if __name__ == "__main__":
    unittest.main()
