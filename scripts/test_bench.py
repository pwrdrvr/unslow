"""Offline checks of the matched work and process-accounting contract."""
import csv
import itertools
from pathlib import Path
import unittest

import bench


class TestComparisons(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "evidence/initial/linux.csv"
        with source.open() as data:
            self.rows = list(csv.DictReader(data))

    def test_replay_old_format(self):
        bench.validate_matrix(self.rows)

    def test_disallow_omission_duplication_or_unequal_processes(self):
        for rows in (self.rows[1:], self.rows + self.rows[:1], [],
                     self.rows[:1] + self.rows[:-1]):
            with self.assertRaises(ValueError):
                bench.validate_matrix(rows)

    def test_changed_field_in_one_arm(self):
        for key in ("budget", "jobs", "rounds", "width", "workers", "clients", "checksum",
                    "spawns", "moves", "cpu_ns_job", "jobs_sec", "p99_ns", "position"):
            changed = [r.copy() for r in self.rows]
            next(r for r in changed if r["engine"] == "unslow4")[key] = "0" if key != "moves" else "1"
            with self.subTest(key=key), self.assertRaises(ValueError):
                bench.validate_matrix(changed)

    def test_equal_but_incorrect_checksums(self):
        for row in self.rows:
            row["checksum"] = "42"
        with self.assertRaises(ValueError):
            bench.validate_matrix(self.rows)

    def test_all_engine_orders(self):
        orders = {tuple(bench.engine_order(i)) for i in range(6)}
        self.assertEqual(orders, set(itertools.permutations(bench.ENGINES)))
        self.assertEqual(bench.engine_order(0), bench.engine_order(6))

    def test_check_complete_plan_even_if_every_arm_omits_a_trial(self):
        plan = dict(repeat=3, cpus=[2], profiles=["chain", "fanout", "yield", "inject"], scale=1)
        bench.validate_matrix(self.rows, **plan)
        for changes in [dict(repeat=4), dict(cpus=[1, 2]), dict(profiles=["chain"]), dict(scale=2)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                bench.validate_matrix(self.rows, **(plan | changes))
        for row in self.rows:
            row["position"] = str(4 - int(row["position"]))
        with self.assertRaisesRegex(ValueError, "order"):
            bench.validate_matrix(self.rows)

    def test_ticks_omitted_when_unavailable(self):
        empty = {"host_ticks": "", "steal_ticks": ""}
        self.assertEqual(bench.host_delta(None, (10, 5)), empty)
        self.assertEqual(bench.host_delta((0, 2), (0, 1)), empty)
        self.assertEqual(bench.host_delta((1, 3), (1, 3)), empty)
        self.assertEqual(bench.host_delta((6, 5), (14, 7)),
                         {"host_ticks": 10, "steal_ticks": 2})
        self.rows[0].update(host_ticks="10", steal_ticks="11")
        with self.assertRaises(ValueError):
            bench.validate_matrix(self.rows)


if __name__ == "__main__":
    unittest.main()
