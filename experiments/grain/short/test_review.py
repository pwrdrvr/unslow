"""Mutation tests for measurement identity, balance and order accounting."""
from collections import Counter, defaultdict
from copy import deepcopy
import csv
import io
import json
import unittest

import order
import review


class Verification(unittest.TestCase):
    def test_orders_cover_positions(self):
        for name, (_, arms) in review.SERIES.items():
            slots = defaultdict(Counter)
            for run in review.plan(name):
                slots[run.key][(run.arm, run.position)] += 1
            self.assertEqual(len(slots), len(review.cases(name)))
            for counts in slots.values():
                self.assertEqual(set(counts), {(a, i) for a in arms for i in range(len(arms))})
                self.assertEqual(len(set(counts.values())), 1)

    def test_every_setting_and_tail(self):
        results = []
        for name in review.SERIES:
            groups = review.read(name, review.archive(name + ".csv"))
            results.extend(review.summary(name, groups))
        self.assertEqual(review.render(results), (review.HERE / "summary.csv").read_text())
        self.assertEqual(sum(r["blocks"] for r in results), 11472)

    def test_lost_or_extra_final_row(self):
        content = review.archive("delay.csv").read().splitlines(keepends=True)
        for rows in (content[:-1], content + [content[-1]]):
            with self.assertRaises(ValueError):
                review.read("delay", io.StringIO("".join(rows)))

    def test_swap_two_arms(self):
        content = review.archive("repeat.csv").read().splitlines(keepends=True)
        content[1], content[2] = content[2], content[1]
        with self.assertRaises(ValueError):
            review.read("repeat", io.StringIO("".join(content)))

    def test_identity_counters_and_clocks(self):
        request = next(review.plan("delay"))
        row = next(csv.DictReader(review.archive("delay.csv")))
        request.validate(row)
        for field in ("arm", "rounds", "profile", "jobs", "checksum", "width", "binary",
                      "owners", "workers", "spawns", "polls", "moves", "host_ticks",
                      "p999_ns", "wall_ns", "user_us", "sys_us", "switches"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                request.validate({**row, field: "-1"})

    def test_reference_percentages_are_paired(self):
        values = {"base": [dict(n=10), dict(n=100), dict(n=200)],
                  "change": [dict(n=20), dict(n=50), dict(n=250)]}
        self.assertEqual(review.contrast(values, "base", "change", "n"), [100, -50, 25])

    def test_no_unslow_counters_for_stock(self):
        for run, row in zip(review.plan("duration"), csv.DictReader(review.archive("duration.csv"))):
            if run.arm == "tokio":
                run.validate(row)
                with self.assertRaises(ValueError):
                    run.validate({**row, "moves": "0"})
                return
        self.fail("no stock launch")

    def test_trace_completeness(self):
        rows = list(order.replay(review.archive("order.jsonl")))
        self.assertEqual((len(rows), sum(r["waves"] for r in rows),
                          sum(r["events"] for r in rows)), (42, 2013, 51238))
        self.assertEqual(review.render(rows), (review.HERE / "order.csv").read_text())

    def test_change_or_duplicate_child(self):
        original = json.loads(next(review.archive("order.jsonl")))
        for index, value in ((0, "producer"), (1, 1), (2, 0), (3, 1), (5, -1)):
            data = deepcopy(original)
            event = next(e for e in data["events"] if e[0] == "child" and e[2] != 0)
            event[index] = value
            with self.subTest(index=index), self.assertRaises(ValueError):
                order.inspect(order.CASES[0], data)


if __name__ == "__main__":
    unittest.main()
