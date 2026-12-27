"""Positive and negative replay checks for the archived stall experiments."""
from collections import Counter
from copy import deepcopy
import gzip
from itertools import permutations
import json
from pathlib import Path
import unittest

import repeat
import trial

HERE = Path(__file__).resolve().parent


def load(name):
    with gzip.open(HERE / (name + ".jsonl.gz"), "rt") as f:
        yield from map(json.loads, f)


class StallStudy(unittest.TestCase):
    def test_every_adjacency_and_position_balanced(self):
        for long in [False, True]:
            blocks = 20 if long else 10
            by_case = {}
            for t, p, case, n, label in trial.plan(long):
                order = by_case.setdefault((case, n), [[] for _ in range(blocks)])[t]
                self.assertEqual(len(order), p)
                order.append(label)
            self.assertEqual(set(trial.cells(long)), by_case.keys())
            for block in by_case.values():
                for order in block:
                    self.assertCountEqual(order, trial.LABELS)
                for positions in zip(*block):
                    self.assertEqual(set(Counter(positions).values()), {blocks // 5})
                adj = Counter(p for order in block for p in zip(order, order[1:]))
                self.assertEqual(len(adj), 20)
                self.assertEqual(set(adj.values()), {blocks // 5})

    def test_archives(self):
        builds = {}
        count = 0
        for name in ("immediate", "quiet", "quiet-long", "reserve", "reserve-long",
                     "final", "final-long"):
            long = name.endswith("-long")
            hashes = next(load(name))
            groups = trial.grouped(load(name), long)
            count += sum(map(len, groups.values()))
            for key, digest in zip(("old", name.removesuffix("-long")),
                                   (hashes["before"], hashes["after"])):
                self.assertEqual(builds.setdefault(key, digest), digest)
            self.assertEqual(len(list(trial.report(groups, long))), 30 if long else 160)
        self.assertEqual(count, 8200)
        self.assertEqual(len(set(builds.values())), 5)
        for arm in ("reserve", "final"):
            runs = list(load(arm + "-repeat"))
            self.assertEqual(runs[0], dict(base1=builds["old"], repeat=builds["old"],
                                           new1=builds[arm]))
            self.assertEqual(len(runs), 109)
            self.assertEqual(len(list(repeat.report(repeat.read(iter(runs))))), 36)

    def test_drop_last_run(self):
        rows = list(load("reserve-long"))
        with self.assertRaisesRegex(ValueError, "longer|shorter"):
            trial.grouped(iter(rows[:-1]), True)

    def test_swapped_arm(self):
        head, a, b, *_ = load("reserve")
        with self.assertRaisesRegex(ValueError, "order"):
            trial.grouped(iter((head, b, a)), False)

    def test_arms_must_be_distinct(self):
        head = next(load("reserve"))
        head["after"] = head["before"]
        with self.assertRaisesRegex(ValueError, "binary ids"):
            trial.grouped(iter([head]), False)

    def test_changed_measurement(self):
        stream = load("quiet")
        next(stream)
        src, step = next((r, s) for r, s in zip(stream, trial.plan(False))
                         if r["label"] == "new4" and r["case"] == "stalled")
        trial.check(src, step, False)
        for keys, value in [
            (("mask",), [21]), (("switches",), -1),
            (("steal_ticks",), 1 + src["host_ticks"]),
            (("primary", "over_1ms"), 0 if src["primary"]["max_ns"] >= 1000000 else 1),
            (("secondary", "total_ns"), 1), (("ops",), 1),
            (("cumulative", "workers"), 0), (("cumulative", "spawns"), 0),
            (("cumulative", "moves"), 2**32), (("cumulative", "stall_moves"), -1),
        ]:
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                row = deepcopy(src)
                obj = row
                for key in keys[:-1]:
                    obj = obj[key]
                obj[keys[-1]] = value
                trial.check(row, step, False)

    def test_each_repeat_order_used_six_times(self):
        orders = [[] for _ in range(36)]
        for t, p, _, _, label in repeat.plan():
            self.assertEqual(len(orders[t]), p)
            orders[t].append(label)
        counts = Counter(map(tuple, orders))
        self.assertEqual(counts, {order: 6 for order in permutations(repeat.LABELS)})

    def test_identical_control(self):
        ids = next(load("reserve-long"))
        ids = dict(base1=ids["before"], new1=ids["after"], repeat=ids["after"])
        with self.assertRaisesRegex(ValueError, "assignments"):
            repeat.read(iter([ids]))


if __name__ == "__main__":
    unittest.main()
