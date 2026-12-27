from collections import Counter
import csv
from itertools import groupby, permutations
import unittest

import trial


class Transfers(unittest.TestCase):
    def test_replay(self):
        results = []
        for name in trial.ARMS:
            groups = trial.read(name)
            self.assertEqual(len(groups), 42)
            self.assertEqual(sum(len(g) for arms in groups.values() for g in arms.values()), 1512)
            results.extend(trial.summary(name, groups))
        with (trial.HERE / "summary.csv").open() as f:
            self.assertEqual(list(csv.DictReader(f)),
                             [{k: str(v) for k, v in r.items()} for r in results])

    def test_balanced_order(self):
        for series, arms in trial.ARMS.items():
            seen = Counter()
            for (_, case), g in groupby(trial.plan(series), key=lambda s: (s[0], s[2:5])):
                block = list(g)
                self.assertEqual([s[1] for s in block], [0, 1, 2])
                seen[case, tuple(s[-1] for s in block)] += 1
            self.assertEqual(seen, {(case, order): 2 for case in trial.CASES
                                    for order in permutations(arms)})

    def test_corrupt(self):
        g = trial.read("wake")
        step = next(trial.plan("wake"))
        first = g[step[2:5]][step[-1]][0]
        for key in ("jobs", "cpu_ns_job", "checksum", "polls", "switches", "arm", "trial"):
            with self.assertRaises(ValueError):
                trial.check(step, {**first, key: "-1"})

    def test_missing_and_permuted(self):
        import gzip
        with gzip.open(trial.HERE / "suspend.csv.gz", "rt") as f:
            rows = list(csv.DictReader(f))
        for bad in (rows[:-1], rows + [rows[-1]], [rows[1], rows[0], *rows[2:]]):
            with self.assertRaises(ValueError):
                trial.group("suspend", bad)

    def test_static_counts(self):
        for arm in ["base", "once", "every", "park", "both"]:
            with (trial.HERE / (arm + "-asm.csv")).open() as f:
                rows = list(csv.DictReader(f))
            runs = [r for r in rows if r["method"] == "Runnable::run"]
            self.assertEqual(len({r["symbol"] for r in runs}), 5)
            present = any(r["method"] == "Lane::retain" for r in rows)
            self.assertEqual(present, arm in {"base", "once", "every"})


if __name__ == "__main__":
    unittest.main()
