"""Offline checks for the cooperative reply comparison."""
from collections import Counter
from itertools import permutations
import json
from pathlib import Path
import unittest

import reply_change
import reply_controls
import replies

RESULTS = Path(__file__).parent / "results" / "replies"


class ReplyChange(unittest.TestCase):
    def test_yield_only_on_expensive_path(self):
        fake = """emit();
    burn(30);
    burn(200);
if slow {
        burn(200);
}
"""
        changed = replies.cooperative(fake)
        self.assertEqual(changed.count("tokio::task::yield_now().await;"), 2)
        self.assertEqual("\n".join(s for s in changed.split("\n") if "yield_now" not in s), fake)
        self.assertIn("if slow {\n        tokio::task::yield_now().await;\n        burn(200);", changed)
        with self.assertRaises(ValueError):
            replies.cooperative(fake.replace("if slow", "burn(200);\nif slow"))

    def test_balanced_process_orders_and_split_export(self):
        whole = list(replies.jobs(8))
        self.assertEqual(whole, list(replies.jobs(4)) + list(replies.jobs(4, 4)))
        self.assertEqual(len(whole), 192)
        for case in replies.CASES:
            for n in replies.WIDTHS:
                order = [[] for _ in range(8)]
                for rep, workers, workload, arm, mode, pos in whole:
                    if (n, case) == (workers, workload):
                        self.assertEqual(pos, len(order[rep]))
                        order[rep].append((arm, mode))
                for block in order:
                    self.assertCountEqual(block, replies.VARIANTS)
                for position in zip(*order):
                    self.assertCountEqual(position, list(replies.VARIANTS) * 2)
                adj = Counter(pair for block in order for pair in zip(block, block[1:]))
                self.assertEqual(adj, Counter(list(permutations(replies.VARIANTS, 2)) * 2))
        with self.assertRaises(ValueError):
            list(replies.jobs(3))

    def test_timed_and_whole_process_costs_are_separate(self):
        r = dict(cpu_ns=50000, seconds=0.01, ns=[600, 700, 810, 1200], delayed=5000,
                 user=0.2, sys=0.03, vol=81, invol=10, workers=[[2], [9]])
        m = replies.measures(r)
        self.assertEqual([m[k] for k in ("cpu_ns", "wall_ns", "delayed_pct", "user_ms",
                                          "system_ms", "switches", "polls")],
                         [5, 1000, 50, 200, 30, 91, 11])

    def test_replay_requires_the_bound_application_and_runtime(self):
        rows = list(replies.read(RESULTS / "pilot.jsonl.gz"))
        before = json.loads((RESULTS / "before.json").read_text())
        self.assertEqual(len(replies.validate(rows, before, 8)), 24)
        for path in (replies.PROBE, replies.BODIES, "Cargo.lock", "src/scheduler.rs",
                     "benches/examples/scheduler_deadlines/cooperative.rs",
                     "bin/stock/narrow", "bin/owner/probe"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                replies.validate(rows, before | {path: "0" * 64}, 8)
        for invalid in (rows[1:] + rows[:1], rows[:-1], rows + rows[-1:]):
            with self.assertRaises(ValueError):
                replies.validate(invalid, before, 8)

    def test_delay_count_must_agree_with_the_same_samples(self):
        rows = list(replies.read(RESULTS / "pilot.jsonl.gz"))
        before = json.loads((RESULTS / "before.json").read_text())
        # At 100 late out of 10,000 the 99th percentile is still on time.
        first = dict(rows[0], delayed=100, ns=[100, 99999, 100000, 120000], p95_ns=200)
        replies.validate([first] + rows[1:], before, 8)
        for late in (10, 101, 10000):
            with self.subTest(delayed=late), self.assertRaisesRegex(ValueError, "percentile"):
                replies.validate([dict(first, delayed=late)] + rows[1:], before, 8)

    def test_control_replay_keeps_order_and_checks_results(self):
        original = reply_controls.read_rows(RESULTS / "open.csv.gz")
        rows = list(reply_controls.summary([original]))
        self.assertEqual(len(rows), 42)
        self.assertTrue(all(r["pairs"] == 6 for r in rows))
        self.assertEqual(sum(r["steal_ticks"] for r in rows), 1032)
        for field in ("trial", "checksum", "build", "switches"):
            corrupt = [original[0] | {field: "0"}] + original[1:]
            with self.subTest(field=field), self.assertRaises(ValueError):
                list(reply_controls.summary([corrupt]))

    def test_new_runtime_cannot_be_substituted_for_the_control(self):
        before, after = (json.loads((RESULTS / f"{label}.json").read_text())
                         for label in ("before", "after"))
        codes = reply_change.identity(before, after)
        self.assertEqual(len(set(codes.values())), 6)
        with self.assertRaises(ValueError):
            reply_change.identity(before, before)
        with self.assertRaises(ValueError):
            reply_change.identity(before, after | {"bin/owner/probe": codes["before", "probe"]})
        rows = list(replies.read(RESULTS / "change.jsonl.gz"))
        groups = reply_change.validate(rows, before, after)
        self.assertEqual(len(groups), 36)
        for case in replies.CASES:
            for mode, expected in (("probe", 60000), ("narrow", 0)):
                late = sum(row["delayed"] for row in groups[case, 1, "after-" + mode])
                self.assertEqual(late, expected)
        for key in ("variant", "binary_sha256", "position", "source", "n"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                reply_change.validate([rows[0] | {key: "wrong"}] + rows[1:], before, after)

    def test_six_treatments_crossed_in_every_block(self):
        rows = list(reply_change.schedule())
        self.assertEqual(len(rows), 216)
        for workload, workers in reply_change.CELLS:
            blocks = [[] for _ in range(6)]
            for rep, n, case, engine, mode, pos in rows:
                if (case, n) == (workload, workers):
                    self.assertEqual(pos, len(blocks[rep]))
                    blocks[rep].append((engine, mode))
            for block in blocks:
                self.assertCountEqual(block, reply_change.ARMS)
            for pos in zip(*blocks):
                self.assertCountEqual(pos, reply_change.ARMS)
            adj = Counter(pair for block in blocks for pair in zip(block, block[1:]))
            self.assertEqual(adj, Counter(permutations(reply_change.ARMS, 2)))


if __name__ == "__main__":
    unittest.main()
