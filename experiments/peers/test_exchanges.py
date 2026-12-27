import csv
import itertools
from pathlib import Path
import unittest

import peer_cases as app
import exchanges
import pairs

DATA = Path(__file__).parent / "results"


class Conversations(unittest.TestCase):
    def test_complete_splits(self):
        for suite, arms in exchanges.TRIALS.items():
            with (DATA / f"{suite}.csv").open() as f:
                stream = csv.DictReader(f)
                count = 0
                for job in pairs.plan(arms, exchanges.CELLS):
                    rows = list(itertools.islice(stream, job[4]))
                    pairs.validate(rows, job)
                    count += 1
                self.assertEqual(count, 162)
                self.assertIsNone(next(stream, None))

    def test_real_programs(self):
        ids = {name: digest for digest, name in
               (x.split() for x in (DATA / "exchanges.sha256").read_text().splitlines())}
        self.assertEqual(len(set(ids.values())), 8)
        total = 0
        for suite in app.RUNS:
            records = list(app.read(DATA / f"{suite}.jsonl.gz"))
            checked = app.verify(suite, records)
            for row in records:
                self.assertEqual(row["binary_sha256"], ids[row["variant"] + "-probe"])
            for name, table in (("", app.summarize), ("-pairs", app.matched)):
                with (DATA / f"{suite}{name}.csv").open() as f:
                    self.assertEqual(list(csv.DictReader(f)), [
                        {k: str(v) for k, v in r.items()} for r in table(checked)])
            total += len(records)
        self.assertEqual(total, 834)

    def test_tampering(self):
        records = list(app.read(DATA / "linked.jsonl.gz"))
        with self.assertRaises(ValueError):
            app.verify("linked", records[:-1])
        for key, value in (("n", 9), ("samples", 1), ("ops", 2), ("source", "other"),
                           ("lanes", [10]), ("binary_sha256", "a"*64), ("rep", 1),
                           ("seconds", float("nan")), ("position", 1)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                app.verify("linked", [{**records[0], key: value}, *records[1:]])

    def test_second_slowest_does_not_hide_a_late_pair(self):
        source = list(app.read(DATA / "linked.jsonl.gz"))[0]
        source["lanes"] = [100]*5 + [700, 735, 740]
        row, = app.summarize({("lanes", 8, "linked"): {0: source}})
        self.assertEqual(row["late_2x"], 1)
        self.assertEqual(row["late_500ms"], 0)
