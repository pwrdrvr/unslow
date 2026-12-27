"""Offline contract checks. Run with python3 -B -m unittest from this directory."""

import collections
import copy
import gzip
from pathlib import Path
import tempfile
import unittest

import calls
import report
import run
import screen

RESULTS = Path(__file__).resolve().parent / "results"


class Plan(unittest.TestCase):
    def test_complete(self):
        for panel, n in zip(
            run.PANELS, [192, 192, 96, 48, 192, 192, 192, 128, 160, 64, 128], strict=True
        ):
            specs = list(run.plan(panel, 8))
            self.assertEqual(n, len(specs))
            self.assertTrue(all(s["jobs"] % s["lanes"] == 0 for s in specs))
            by_case = collections.defaultdict(list)
            for s in specs:
                by_case[s["case"]].append(s)
            for case, rows in by_case.items():
                with self.subTest(panel=panel, case=case):
                    width = len(rows) // 8
                    positions = collections.Counter(
                        (s["server"], s["client"], s["position"]) for s in rows
                    )
                    self.assertEqual(len(positions), width**2)
                    self.assertEqual(set(positions.values()), {8 // width})
                    neighbors = collections.Counter(
                        (report.label(a), report.label(b))
                        for a, b in zip(rows, rows[1:])
                        if a["block"] == b["block"]
                    )
                    self.assertEqual(len(neighbors), width * (width - 1))
                    self.assertEqual(set(neighbors.values()), {8 // width})

    def test_masks_and_alternatives(self):
        for panel in run.PANELS:
            for s in run.plan(panel, 1):
                masks = run.cpus(s)
                self.assertEqual(len(set().union(*masks.values())), sum(map(len, masks.values())))
                if panel in run.CLIENT_LAYOUT:
                    self.assertEqual(s["server"], "tokio")
                if panel in run.EXTERNAL:
                    self.assertEqual(s["client"], "oha")
                self.assertEqual(
                    s["qps"], {"paced": 4000, "steady": 25000, "sustained": 25000}.get(panel, 0)
                )

    def test_long(self):
        for panel, parent in (("long-web", "web4"), ("long-load", "load3")):
            original = {report.label(r) + r["case"]: r for r in run.plan(parent, 1)}
            for s in run.plan(panel, 1):
                self.assertEqual(s["jobs"], 3 * original[report.label(s) + s["case"]]["jobs"])


class Accounting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = report.read_panel(RESULTS, "pool")
        cls.oha = report.read_panel(RESULTS, "oha")
        cls.quote = next(r for r in cls.pool if r["spec"]["case"] == "quote")

    def test_exact_work(self):
        for role, k in (
            ("catalog", "calls"),
            ("web", "connections"),
            ("web", "calls"),
            ("load", "received"),
            ("load", "jobs"),
            ("load", "warm"),
            ("load", "ids"),
            ("load", "sent"),
            ("web", "voluntary"),
        ):
            with self.subTest(role=role, key=k):
                row = copy.deepcopy(self.quote)
                row[role][k] += 1
                with self.assertRaises(ValueError):
                    run.validate(row, self.quote["spec"])

    def test_oha_status(self):
        for name in ("errors", "received", "status"):
            row = copy.deepcopy(self.oha[0])
            row["load"][name] += 1
            with self.assertRaises(ValueError):
                run.validate(row, row["spec"])

    def test_external_reconnects_and_incomplete_concurrency(self):
        for delta in (-1, 1):
            row = copy.deepcopy(self.oha[0])
            row["web"]["connections"] += delta
            if row["catalog"]:
                row["catalog"]["connections"] += delta
            with self.assertRaisesRegex(ValueError, "accepted socket"):
                run.validate(row, row["spec"])

    def test_trailing_run_missing(self):
        with tempfile.TemporaryDirectory() as d:
            with (
                gzip.open(RESULTS / "oha.rows.gz", "rb") as src,
                gzip.open(Path(d) / "oha.rows.gz", "wb") as dst,
            ):
                dst.writelines(src.readlines()[:-1])
            with self.assertRaises(ValueError):
                report.read_panel(Path(d), "oha")

    def test_repeated_arm(self):
        with self.assertRaises(ValueError):
            report.group([*self.pool, self.pool[-1]])

    def test_process_sum(self):
        row = self.quote
        parts = [row["web"], row["load"]["costs"], row["catalog"]]
        expected = (
            1000 * sum(c[k] for c in parts for k in ("user_us", "sys_us")) / row["spec"]["jobs"]
        )
        self.assertAlmostEqual(report.costs(row)["total_cpu_ns"], expected)

    def test_alarms(self):
        self.assertEqual(screen.verdict((0.95, 1.05, 1.05, 1.10)), "win")
        self.assertEqual(screen.verdict((0.85, 1.2, 1, 1.11)), "loss")
        self.assertEqual(screen.verdict((1.01, 1.11, 1, 1)), "other")
        self.assertEqual(list(screen.evaluate(self.oha)), [])

    def test_syscalls(self):
        data = "44.21 0.500176 193 372 29 futex\n22.65 0.038123 341 145 epoll_wait\n100.00 0.901294 111 801 30 total"
        totals = calls.counts(data)
        self.assertEqual((totals["futex"], totals["epoll_wait"], totals["writev"]), (372, 145, 0))
        with self.assertRaises(ValueError):
            calls.counts(data + data)

    def test_screen(self):
        screen.verify(RESULTS, run.PRIMARY, report.BLOCKS, True)


if __name__ == "__main__":
    unittest.main()
