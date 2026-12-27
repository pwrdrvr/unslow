import copy
import json
import unittest
from pathlib import Path

from check import clients, snapshots

HERE = Path(__file__).resolve().parent


class Profiles(unittest.TestCase):
    def setUp(self):
        self.rows = list(map(json.loads, (HERE / "clients.jsonl").read_text().splitlines()))

    def owner(self, name):
        return next(r for r in self.rows if (r["case"], r["role"]) == (name, "owner"))

    def test_complete(self):
        self.assertEqual(clients(self.rows), {"ran": 26, "tested": 4, "rejected_missing_multi": 2})

    def test_missing_and_duplicate(self):
        for rows in (self.rows[:-1], self.rows + self.rows[:1], self.rows[:1] + self.rows[:-1]):
            with self.assertRaises(ValueError):
                clients(rows)

    def test_wrong_body_or_request(self):
        r = self.owner("test")
        r["source"] = self.owner("paused")["source"]
        with self.assertRaises(ValueError):
            clients(self.rows)

    def test_hidden_multithread_feature(self):
        r = self.owner("current")
        r["stock_features"] = sorted(r["stock_features"] + ["rt-multi-thread"])
        with self.assertRaises(ValueError):
            clients(self.rows)

    def test_hidden_utility_runtime(self):
        r = self.owner("io")
        r["stock_features"] = sorted(r["stock_features"] + ["rt"])
        with self.assertRaises(ValueError):
            clients(self.rows)

    def test_unrequested_driver(self):
        r = self.owner("timer_only")
        r["stock_features"] = sorted(r["stock_features"] + ["net"])
        with self.assertRaises(ValueError):
            clients(self.rows)

    def test_accidental_compile(self):
        self.owner("no_multi")["result"] = "ran"
        with self.assertRaises(ValueError):
            clients(self.rows)

    def test_restore_failed_diagnostic(self):
        original = json.loads((HERE.parent / "results/fixtures.json").read_text())
        recorded = json.loads((HERE / "snapshots.json").read_text())
        snapshots(recorded, original)
        changed = copy.deepcopy(recorded)
        changed["owner"]["rt"] = original["owner"]["narrow_checks"]
        with self.assertRaises(ValueError):
            snapshots(changed, original)


if __name__ == "__main__":
    unittest.main()
