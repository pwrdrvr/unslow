"""Artifact consistency, counterexample checks and completion invariants."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import unittest

from replay import read, report, verify


HERE = Path(__file__).resolve().parent


def records(mode):
    return read(HERE / f"{mode}-raw.csv.gz")


class Replay(unittest.TestCase):
    def test_three_captures(self):
        bins, answers = {}, {}
        for mode, total in (("switch", 738), ("boundary", 324), ("build", 492)):
            out = StringIO()
            with redirect_stdout(out), redirect_stderr(StringIO()):
                trials = verify(mode, records(mode), digests=bins, answers=answers)
                report(trials)
            self.assertEqual(sum(len(r) for series in trials.values() for r in series.values()), total)
            self.assertEqual(out.getvalue(), (HERE / f"{mode}.csv").read_text())
        self.assertEqual(set(bins), {"normal", "wait", "probe"})
        self.assertEqual(len(answers), 21)
        for n in (1, 4, 8):
            self.assertEqual(answers["late", n], 7563365533566091371)

    def test_every_arm_and_recall(self):
        trials = verify("switch", records("switch"))
        for (shape, n, mult, _), blocks in trials.items():
            for rows in blocks.values():
                if shape == "idle":
                    self.assertEqual(sum(row["checks"] for row in rows.values()), 0)
                if n * mult == 1:
                    continue
                for key in ("four", "six"):
                    row = rows[key]
                    if shape == "late":
                        self.assertEqual((row["armed"], row["recalls"], row["stalls"]), (24, 24, 24))
                    elif shape == "hold":
                        self.assertEqual((row["armed_at_start"], row["checks"]), (1, 0))
                    elif shape == "light":
                        self.assertEqual(row["armed"], 0)

    def test_missing_window(self):
        self.assertRaises(ValueError, verify, "build", list(records("build"))[:-1])

    def test_mutated_field(self):
        for mode, shape, field, bad, reason in (
            ("build", "late", "stalls", "23", "missing rescue"),
            ("build", "idle", "arm", "probe", "invocation order"),
            ("build", "waves", "binary", "bad", "binary"),
            ("build", "light", "spawns", "0", "accepted jobs"),
            ("boundary", "late", "gap_us", "17", "invocation order"),
            ("boundary", "late", "samples", "1 2", "sample count"),
            ("switch", "hold", "threshold", "9", "mode"),
            ("switch", "slots", "switches", "123456", "switch count"),
            ("switch", "compute", "checksum", "0", "useful work"),
        ):
            with self.subTest(mode=mode, field=field):
                rows = list(records(mode))
                next(row for row in rows if row["shape"] == shape)[field] = bad
                with self.assertRaisesRegex(ValueError, reason):
                    verify(mode, rows)

    def test_no_relabelled_binary(self):
        rows = list(records("build"))
        for row in rows:
            row["binary"] = rows[0]["binary"]
        self.assertRaisesRegex(ValueError, "same binary", verify, "build", rows)


if __name__ == "__main__":
    unittest.main()
