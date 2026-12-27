"""Offline negative controls for the frozen Linux records."""
from collections import Counter
import csv
import io
import json
import unittest

import deadlines
import report
from stage import HERE

DATA = HERE / "results"


def load(name):
    return list(report.read(DATA / (name + ".jsonl.gz")))


def as_csv(rows):
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return f.getvalue()


class Coverage(unittest.TestCase):
    def setUp(self):
        self.records = list(map(load, ["tests", "links", "smoke", "applications"]))

    def summary(self):
        return list(report.summarize(*self.records, frozen=True))

    def test_replay(self):
        rows = self.summary()
        self.assertEqual(as_csv(rows), (DATA / "coverage.csv").read_text())
        for arm in ("owner", "stock"):
            counts = Counter()
            for row in rows:
                if row["kind"] == "test" and row["arm"] == arm:
                    counts.update({k: v for k, v in row.items() if isinstance(v, int)})
            self.assertEqual(counts["cases_started"], 1557)
            self.assertEqual(counts["timeout"], 2 if arm == "owner" else 0)
            self.assertEqual(counts["FAILED"], 12 if arm == "owner" else 0)
            self.assertEqual(counts["ok"], 1543 if arm == "owner" else 1557)
            self.assertEqual(counts["unrun"], 0)

    def test_missing_target(self):
        self.records[0].pop()
        with self.assertRaisesRegex(ValueError, "unpaired"):
            self.summary()

    def test_missing_case_on_both_sides(self):
        for row in self.records[0]:
            if row["target"] == "macros_main":
                del row["cases"]["main_with_spawn"]
        with self.assertRaisesRegex(ValueError, "test inventory"):
            self.summary()

    def test_missing_smoke_pair(self):
        self.records[2] = [r for r in self.records[2] if r["args"] != ["ping", 4, 16]]
        with self.assertRaisesRegex(ValueError, "scheduler inventory"):
            self.summary()

    def test_empty_does_not_count_as_run(self):
        row = next(d for d in self.records[0] if d["status"] == "empty")
        row["status"] = "passed"
        with self.assertRaisesRegex(ValueError, "empty file"):
            self.summary()

    def test_replacement_for_a_bad_result(self):
        row = next(d for d in self.records[0] if d["status"] == "timeout")
        row["status"] = "passed"
        with self.assertRaisesRegex(ValueError, "invalid pass"):
            self.summary()

    def test_repeated_subset(self):
        row = next(d for d in self.records[0] if d["status"] == "timeout")
        row["attempts"][-1]["exact"] = row["attempts"][1]["exact"]
        with self.assertRaisesRegex(ValueError, "resumption"):
            self.summary()

    def test_changed_artifact(self):
        self.records[1][0]["source_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "source"):
            self.summary()

    def test_unbuilt_program(self):
        row = next(r for r in self.records[3] if r["status"] == "compile_error")
        row["status"] = "passed"
        with self.assertRaisesRegex(ValueError, "no executable"):
            self.summary()


class Applications(unittest.TestCase):
    def setUp(self):
        self.rows = load("edits")
        self.manifest = json.loads((DATA / "variants.json").read_text())

    def validate(self):
        return deadlines.validate(self.rows, self.manifest, 8)

    def test_replay(self):
        groups = self.validate()
        rows = list(deadlines.summarize(groups))
        self.assertEqual(as_csv(rows), (DATA / "deadlines.csv").read_text())
        self.assertEqual(len(groups), 24)
        for group in groups.values():
            self.assertEqual(Counter(x["position"] for x in group.values()), dict.fromkeys(range(4), 2))

    def test_reject_incomplete(self):
        self.rows.pop()
        with self.assertRaises(ValueError):
            self.validate()

    def test_reject_missing_work(self):
        self.rows[0]["ops"] -= 1
        with self.assertRaisesRegex(ValueError, "work"):
            self.validate()

    def test_reject_different_binary(self):
        self.rows[-1]["binary_sha256"] = "1" * 64
        with self.assertRaisesRegex(ValueError, "binary"):
            self.validate()

    def test_reject_paired_reordering(self):
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        with self.assertRaisesRegex(ValueError, "order"):
            self.validate()

    def test_reject_nonfinite_tail(self):
        self.rows[0]["ns"][1] = float("nan")
        with self.assertRaisesRegex(ValueError, "latency"):
            self.validate()


if __name__ == "__main__":
    unittest.main()
