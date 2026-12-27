"""Offline checks for the complete grid and incorrect or incomplete process rows."""
from collections import Counter, defaultdict
import csv
import io
import unittest

import study


class Matched(unittest.TestCase):
    def test_all_caller_positions_and_engine_orders(self):
        positions = defaultdict(Counter)
        engines = defaultdict(lambda: defaultdict(list))
        for item in study.plan("groups"):
            positions[item.key][item.pos] += 1
            if item.pos == 0:
                engines[item.profile, item.budget][item.block].append(item.engine)
        self.assertEqual(len(positions), 270)
        self.assertTrue(all(p == Counter(range(6)) for p in positions.values()))
        self.assertEqual(len(engines), 15)
        self.assertTrue(all(len(set(map(tuple, p.values()))) == 6 for p in engines.values()))

    def test_all_threshold_orders(self):
        orders = defaultdict(lambda: defaultdict(list))
        for item in study.plan("depth"):
            orders[item.profile, item.width, item.budget][item.block].append(item.arm)
        self.assertEqual(len(orders), 64)
        for blocks in orders.values():
            self.assertEqual(len(set(map(tuple, blocks.values()))), 6)

    def test_tail_group_and_client(self):
        self.assertEqual(study.task_count(256, 128, 0), 257)
        self.assertEqual(study.task_count(256, 128, 8), 33)
        self.assertEqual(study.task_count(256, 129, 8), 34)
        self.assertEqual(study.task_count(9, 8, 16), 3)

    def test_capture_validation(self):
        for series, n in (("depth", 1152), ("groups", 1620)):
            entries = study.read(series, study.load(series))
            self.assertEqual(sum(map(len, entries.values())), n)
        self.assertEqual(study.summary(study.DIGESTS).encode(),
                         (study.HERE / "summary.csv").read_bytes())

    def test_last_launch_cannot_be_omitted_or_repeated(self):
        raw = study.load("depth").splitlines(keepends=True)
        for bad in (raw[:-1], raw + raw[-1:]):
            with self.assertRaises(ValueError):
                study.read("depth", b"".join(bad))

    def test_disagreeing_input(self):
        steps = study.plan("depth")
        rows = csv.DictReader(io.StringIO(study.load("depth").decode()))
        step, row = next((step, row) for step, row in zip(steps, rows)
                         if step.engine == "unslow1")
        step.validate(row)
        for key in ("block", "engine_pos", "engine", "profile", "checksum", "binary", "grain",
                    "configured", "workers", "owners", "width", "budget", "polls", "moves",
                    "spawns", "cpu_ns_job", "wall_ns", "p99_ns", "switches", "steal_ticks"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                step.validate(dict(row, **{key: "-1"}))

    def test_per_process_ratios(self):
        # The ratio of median clocks can differ from the median of paired ratios.
        base = ("tiny", 512, 8, "unslow1", 0)
        other = (*base[:4], 8)
        mock = study.read("groups", study.load("groups"))
        for index, (before, after) in enumerate(zip([2, 2, 2, 10, 10, 10], [1, 1, 1, 4, 4, 4])):
            mock[base][index]["wall_ns"] = str(before)
            mock[other][index]["wall_ns"] = str(after)
        contrast = next(r for r in study.contrasts("groups", mock)
                        if (r["profile"], r["budget"], r["arm"], r["grain"],
                            r["reference"], r["ref_grain"]) ==
                           ("tiny", 8, "unslow1", 8, "unslow1", 0))
        self.assertEqual(contrast["wall_ns_pct"], "-55.00")


if __name__ == "__main__":
    unittest.main()
