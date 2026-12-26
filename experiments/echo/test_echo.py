"""Replay every retained comparison and reject bad inputs."""
from contextlib import redirect_stdout
import csv
from io import StringIO
from pathlib import Path
import unittest

import confirm
import echo


ROOT = Path(__file__).resolve().parent


class EchoChecks(unittest.TestCase):
    def test_early_screens(self):
        for name, count in (("initial", 216), ("screen", 288)):
            with self.subTest(name=name):
                self.assertEqual(len(list(echo.plan(name))), count)
                with redirect_stdout(StringIO()) as buf:
                    echo.summary(ROOT / f"{name}.csv", name)
                self.assertEqual(buf.getvalue(), (ROOT / f"{name}.md").read_text())

    def test_options_and_deadlines(self):
        self.assertEqual(len(list(confirm.plan("options"))), 288)
        self.assertEqual(len(list(confirm.plan("timers"))), 36)
        with redirect_stdout(StringIO()) as buf:
            confirm.summary(ROOT / "driver.json")
        self.assertEqual(buf.getvalue(), (ROOT / "driver.md").read_text())

    def test_changed_work_and_placement_do_not_validate(self):
        with (ROOT / "initial.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        for key, value in (("checksum", "1"), ("clients", "2"), ("affinity", "open"),
                           ("build", "drain"), ("trial", "2"), ("engine", "tokio")):
            with self.subTest(field=key), self.assertRaises(ValueError):
                echo.read([{**rows[0], key: value}, *rows[1:]], "initial")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            echo.read(rows[:-1], "initial")

    def test_driver_waits_are_opt_in(self):
        item = next(confirm.plan("options"))
        with (ROOT / "driver-options-pin.csv").open(newline="") as f:
            row = next(csv.DictReader(f))
        self.assertEqual(item["arm"], "off")
        confirm.check(row, item, "options", "pin")
        with self.assertRaisesRegex(ValueError, "unexpected wait"):
            confirm.check({**row, "io_waits": "1"}, item, "options", "pin")
        with self.assertRaisesRegex(ValueError, "wrong mask"):
            confirm.check(row, item, "options", "open")


if __name__ == "__main__":
    unittest.main()
