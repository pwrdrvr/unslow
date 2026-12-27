from contextlib import redirect_stderr, redirect_stdout
import csv
from io import StringIO
from pathlib import Path
import unittest

from interleave import explore
import confirm
import observe
from report import check, read, report


HERE = Path(__file__).resolve().parent


class Coverage(unittest.TestCase):
    def setUp(self):
        self.rows = list(read(HERE / "runs.jsonl.gz"))

    def test_complete(self):
        buf = StringIO()
        with redirect_stdout(buf), redirect_stderr(StringIO()):
            report(check(self.rows, 24))
        self.assertEqual(buf.getvalue(), (HERE / "effects.csv").read_text())

    def test_partial(self):
        with self.assertRaises(ValueError):
            check(self.rows[:-1], 24)

    def test_wrong_order(self):
        self.rows[-1], self.rows[-2] = self.rows[-2], self.rows[-1]
        self.assertRaisesRegex(ValueError, "order", check, self.rows, 24)

    def test_changed_count(self):
        self.rows[10]["ops"] -= 1
        self.assertRaisesRegex(ValueError, "work mismatch", check, self.rows, 24)

    def test_changed_executable(self):
        self.rows[-3]["binary"] = self.rows[12]["binary"] = "3" * 64
        self.assertRaisesRegex(ValueError, "binary drift", check, self.rows, 24)

    def test_inverted_percentile(self):
        self.rows[1]["ns"][1] = self.rows[1]["ns"][2] + 1
        self.assertRaisesRegex(ValueError, "batch latencies", check, self.rows, 24)

    def test_bad_cpu_accounting(self):
        self.rows[1]["steal"] = self.rows[1]["ticks"] + 1
        self.assertRaisesRegex(ValueError, "clock bounds", check, self.rows, 24)


class LongRun(unittest.TestCase):
    def setUp(self):
        self.rows = list(read(HERE / "confirm.jsonl.gz"))

    def test_replay_with_same_executables(self):
        bins = {r["arm"]: r["binary"] for r in read(HERE / "runs.jsonl.gz")}
        for row in self.rows:
            self.assertEqual(row["binary"], bins[row["arm"]])
        buf = StringIO()
        with redirect_stdout(buf):
            confirm.render(self.rows)
        self.assertEqual(buf.getvalue(), (HERE / "long.csv").read_text())

    def test_short_control(self):
        self.rows[0]["rounds"] = 12000
        self.assertRaisesRegex(ValueError, "rounds", confirm.render, self.rows)

    def test_missing_pair(self):
        self.assertRaises(ValueError, confirm.render, self.rows[:-2])


class Active(unittest.TestCase):
    def setUp(self):
        with (HERE / "observation.csv").open() as f:
            self.rows = list(csv.DictReader(f))

    def test_sampling(self):
        buf = StringIO()
        with redirect_stdout(buf):
            observe.render(observe.load(self.rows))
        self.assertEqual(buf.getvalue(), (HERE / "observers.csv").read_text())

    def test_wrong_frequency(self):
        self.rows[0]["reads"] = "-1"
        self.assertRaisesRegex(ValueError, "frequency", observe.load, self.rows)

    def test_checksum(self):
        self.rows[-1]["checksum"] = "0"
        self.assertRaisesRegex(ValueError, "sum", observe.load, self.rows)

    def test_changed_source(self):
        self.rows[1]["source"] = "1" * 64
        self.assertRaisesRegex(ValueError, "source", observe.load, self.rows)

    def test_bad_switch_total(self):
        self.rows[-2]["switches"] = str(int(self.rows[-2]["switches"]) + 1)
        self.assertRaisesRegex(ValueError, "switch", observe.load, self.rows)

    def test_partial(self):
        self.assertRaises(ValueError, observe.load, self.rows[:-1])


class Algorithm(unittest.TestCase):
    def test_sequential_interleavings(self):
        self.assertGreater(explore("elr")["low"], 0)
        self.assertGreater(explore("rel")["high"], 0)
        self.assertEqual(explore("relrelr!"), {"stable": 599, "retried": 41282, "fallback": 449734})


if __name__ == "__main__":
    unittest.main()
