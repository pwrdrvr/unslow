from collections import Counter
import copy
import csv
import gzip
import json
import unittest

import study
import syscall_replay as calls
import waves


def read_csv(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def archived(name):
    with gzip.open(study.HERE / "data" / f"{name}.csv.gz", "rt") as f:
        return list(csv.DictReader(f))


class Matrix(unittest.TestCase):
    def test_complete(self):
        self.assertEqual([len(list(r.plan())) for r in study.RUNS.values()],
                         [648, 1584, 1344, 640, 896])
        self.assertEqual(study.derived(), (study.HERE / "summary.csv").read_text())

    def test_positions_and_order(self):
        for run in study.RUNS.values():
            plan = list(run.plan())
            self.assertEqual(len(plan), len(set(plan)))
            counts = Counter((key, n, engine, arm, pos) for _, pos, key, n, engine, arm in plan)
            self.assertEqual(set(counts.values()), {run.cycles // len(run.arms)})
            size = len(run.arms)
            for i in range(0, len(plan), size):
                block = plan[i:i+size]
                self.assertEqual([r[1] for r in block], list(range(size)))
                self.assertEqual(set(r[-1] for r in block), set(run.arms))
                self.assertEqual(len({(r[0], *r[2:-1]) for r in block}), 1)

    def test_rejects_short_and_padded_files(self):
        rows = archived("position")
        for bad in (rows[:-1], rows + rows[:1]):
            with self.assertRaises(ValueError):
                study.group(study.RUNS["position"], bad)

    def test_rejects_content_errors(self):
        step = next(study.RUNS["position"].plan())
        row = archived("position")[0]
        for field in ("profile", "arm", "checksum", "width", "jobs", "owners", "switches",
                      "host_ticks", "cpu_ns_job", "moves", "wall_ns", "spawns", "max_ns"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                study.validate(step, dict(row, **{field: "-1"}))

    def test_distinguishes_median_of_ratios(self):
        before = [{"m": n} for n in (1, 5, 100)]
        after = [{"m": n} for n in (2, 10, 3)]
        self.assertEqual(study.delta(before, after, "m"), "100.000")
        self.assertEqual(study.delta([{"m": 0}], [{"m": 3}], "m"), "")

    def test_reused_binaries(self):
        seen = {}
        lines = (study.HERE / "executables.sha256").read_text().splitlines()
        self.assertEqual(len(lines), 48)
        for line in lines:
            digest, filename = line.split()
            series, arm, *_, binary = filename.split("/")
            self.assertIn(arm, study.RUNS[series].arms)
            self.assertEqual(seen.setdefault((arm, binary), digest), digest)
        rows = read_csv(study.HERE / "syscalls.csv")
        calls.validate(rows)
        for row in rows:
            self.assertEqual(row["sha256"], seen[row["arm"], "compare"])
        with self.assertRaises(ValueError):
            calls.validate(rows[:-1])
        with self.assertRaises(ValueError):
            calls.validate([*rows, rows[0]])


class Spans(unittest.TestCase):
    @staticmethod
    def get(series):
        with gzip.open(study.HERE / "data" / f"{series}.jsonl.gz") as f:
            return list(map(json.loads, f))

    def test_workload(self):
        for series in waves.ARMS:
            records = self.get(series)
            waves.check(records, series)
            self.assertEqual(sum(len(x["waves"]) for x in records), 3072)

    def test_inconsistent_aggregate(self):
        records = self.get("wakes")
        first = records[0]
        for field in ("finish", "issue", "done"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                r = copy.deepcopy(first)
                r["waves"][0][field] = -1
                waves.check([r, *records[1:]], "wakes")
        with self.assertRaises(ValueError):
            waves.check([dict(first, remote=waves.JOBS+1), *records[1:]], "wakes")

    def test_cross_worker_count(self):
        records = self.get("stock")
        records[1]["row"]["cross_edges"] = "-1"
        with self.assertRaises(ValueError):
            waves.check(records, "stock")


if __name__ == "__main__":
    unittest.main()
