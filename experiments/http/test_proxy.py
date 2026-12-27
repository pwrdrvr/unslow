from collections import Counter
from copy import deepcopy
import itertools
import unittest

import orders
import report
import screen
from proxy import build, matrix


class Placement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = build.HERE / "results"
        cls.rows = matrix.read(cls.root)

    def test_runtime_and_totals(self):
        self.assertEqual(len(self.rows), 128)
        self.assertEqual(sum(r["load"]["jobs"] for r in self.rows), 2560000)
        self.assertEqual(build.graph(build.HERE / "T.lock"), build.graph(build.HERE / "U.lock"))
        self.assertEqual(len(matrix.groups(self.rows)), 20)
        for name, fn in (("pairs", report.paired), ("screen", screen.evaluate)):
            actual = report.table(fn(self.rows, grouping=matrix.groups))
            self.assertEqual(actual, (self.root / (name + ".csv")).read_text())

    def test_no_unchanged_path_or_wrong_shape(self):
        base = next(r for r in self.rows if r["engine"] == "U" and r["pooled"])
        for key, bad in [
            ("identity", ["engine", "tokio::runtime::handle::Handle", *base["identity"][2:]]),
            ("identity", [*base["identity"][:2], "CurrentThread", "1"]),
            ("pooled", False),
            ("lanes", 19),
            ("origin", [6]),
            ("mask", [1]),
            ("binaries", dict(base["binaries"], U=base["binaries"]["T"])),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                matrix.validate(dict(base, **{key: bad}), base["spec"])

    def test_missing_work_and_plan_changes(self):
        original = self.rows[0]
        for key, field in (
            ("catalog", "calls"),
            ("load", "ids"),
            ("load", "received"),
            ("web", "switches"),
        ):
            copy = deepcopy(original)
            copy[key][field] -= 1
            with self.assertRaises(ValueError):
                matrix.validate(copy, original["spec"])
        with self.assertRaises(ValueError):
            matrix.validate(original, self.rows[1]["spec"])
        with self.assertRaises(ValueError):
            list(screen.evaluate([*self.rows, original], grouping=matrix.groups))

    def test_random_order_is_replayable_and_balanced(self):
        for labels in ("TU", "TUSH"):
            for seed in matrix.SEEDS:
                block = [orders.order(labels, seed, i) for i in range(len(labels))]
                for col in zip(*block, strict=True):
                    self.assertCountEqual(labels, col)
                self.assertEqual(
                    Counter(y for x in block for y in itertools.pairwise(x)),
                    Counter(itertools.permutations(labels, 2)),
                )

        def sequence(seed):
            return [(r["width"], r["arm"]) for r in matrix.plan(seed)]

        self.assertNotEqual(*map(sequence, matrix.SEEDS))
        self.assertEqual(sequence(matrix.SEEDS[0]), sequence(matrix.SEEDS[0]))
