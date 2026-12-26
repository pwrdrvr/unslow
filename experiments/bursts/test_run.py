"""Offline checks for the comparison plan and for any retained results."""
from collections import defaultdict
from contextlib import redirect_stdout
import csv
from io import StringIO
from itertools import permutations
import json
from pathlib import Path
import unittest

import arrival
import boundaries
import comparison
import confirm
import interval
import lease
import report
import run
import splits
import results


class PairedStudy(unittest.TestCase):
    def test_plan_is_balanced_in_both_strata(self):
        orders = defaultdict(lambda: defaultdict(list))
        for item in run.plan():
            key = item["profile"], item["budget"], item["pool"]
            orders[key][item["trial"]].append(item["arm"])
            self.assertEqual(item["engine"], "tokio" if item["arm"] == "tokio" else item["pool"])
        self.assertEqual(set(orders), set(run.settings()))
        self.assertEqual(len(orders), 74)
        for trials in orders.values():
            self.assertEqual({tuple(v) for v in trials.values()}, set(permutations(run.ARMS)))

    def test_reject_wrong_arm_order_and_work_count(self):
        path = run.ROOT / "evidence/measurements/m2/all.csv"
        with path.open() as f:
            row = next(r for r in csv.DictReader(f) if r["engine"] == "unslow1")
        item = next(run.plan())
        row.update({k: str(v) for k, v in item.items()})
        run.validate(row, item)
        for key, value in (("arm", "after"), ("engine", "tokio"), ("position", "3"),
                           ("jobs", "1"), ("checksum", "1"), ("workers", "2")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                run.validate({**row, key: value}, item)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            list(run.summarize([row]))

    def test_retained_experiments(self):
        files = list(Path(__file__).parent.glob("*-wave.json"))
        self.assertTrue(files)
        for info in files:
            with self.subTest(host=info.stem):
                self.assertEqual(json.loads(info.read_text())["revisions"], run.VERSIONS)
                with info.with_suffix(".csv").open(newline="") as f:
                    rows = list(run.summarize(csv.DictReader(f)))
                self.assertEqual(len(rows), 222)
                saved = info.with_name(info.stem.removesuffix("-wave") + ".md")
                with redirect_stdout(StringIO()) as buf:
                    report.report(info.with_suffix(".csv"))
                self.assertEqual(buf.getvalue(), saved.read_text())

    def test_mac_controls_are_complete_and_match_the_linux_workload(self):
        root = Path(__file__).parent
        mac = json.loads((root / "m2-wave.json").read_text())
        linux = json.loads((root / "linux-wave.json").read_text())
        self.assertEqual(mac["inputs"], linux["inputs"])
        with (root / "m2-rescue.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 12)
        self.assertEqual({(r["engine"], int(r["budget"])) for r in rows},
                         {(e, n) for e in run.bench.ENGINES for n in (1, 2, 4, 8)})
        for row in rows:
            self.assertEqual((row["rounds"], row["fuse_ms"]), ("100", "20"))
            self.assertLessEqual(int(row["before_fuse"]), 100)
            self.assertEqual(int(row["workers"]), int(row["budget"]) *
                             (4 if row["engine"] == "unslow4" else 1))
            tails = [int(row[key]) for key in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
            self.assertEqual(tails, sorted(tails))
        with (root / "m2-calibrate.csv").open() as f:
            controls = list(csv.DictReader(f))
        expected = {"control", "os_yield"}
        for engine in run.bench.ENGINES:
            expected.update({engine + "_yield", engine + "_idle_8"})
        self.assertEqual({r["case"] for r in controls}, expected)
        self.assertEqual(len(controls), len(expected))
        for row in controls:
            self.assertEqual(int(row["iterations"]), 0 if "idle" in row["case"] else 200000)
            self.assertEqual(int(row["switches"]), int(row["voluntary"]) +
                             int(row["involuntary"]))

    def test_release_comparison_and_traces(self):
        root = Path(__file__).parent
        case = comparison.study()
        csv_path = root / "comparison.csv"
        manifest, medians, raw = report.read(csv_path, case)
        self.assertEqual(len(medians), 318)
        self.assertEqual(len(raw), 636)
        self.assertEqual(manifest["inputs"], json.loads(
            (root / "m2-wave.json").read_text())["inputs"])
        with redirect_stdout(StringIO()) as buf:
            report.report(csv_path, case)
        self.assertEqual(buf.getvalue(), csv_path.with_suffix(".md").read_text())
        with (root / "comparison-pinned.csv").open() as f:
            pinned = list(csv.DictReader(f))
        with redirect_stdout(StringIO()) as buf:
            results.table(results.compare(pinned))
        self.assertTrue((root / "comparison-pinned.md").read_text().endswith(buf.getvalue()))

        profiles = {"chain", "fanout", "tiny128", "medium128", "heavy32",
                    "heavy128", "heavy129", "skew"}
        for version in ("before", "after"):
            with (root / f"comparison-{version}-calls.csv").open() as f:
                traces = list(csv.DictReader(f))
            engines = ["unslow1", "unslow4"] + (["tokio"] if version == "before" else [])
            keys = {(n, e) for n in profiles for e in engines}
            self.assertEqual(len(traces), len(keys))
            self.assertEqual({(r["profile"], r["engine"]) for r in traces}, keys)
            for trace in traces:
                pool = trace["engine"]
                arm = "tokio" if pool == "tokio" else version
                if arm == "tokio":
                    pool = "unslow1"
                original = raw[trace["profile"], 8, pool, "1"][arm]
                for key in ("engine", "case", "budget", "jobs", "clients", "width",
                            "rounds", "checksum"):
                    self.assertEqual(trace[key], original[key])
                self.assertGreaterEqual(int(trace["total"]), int(trace["futex"]))

    def test_rejected_transfer_schedules(self):
        for name in splits.ARMS:
            with self.subTest(name=name):
                groups = splits.read(name, Path(__file__).with_name(name + ".csv"))
                self.assertEqual(len(groups), 90)
                self.assertTrue(all(len(v) == 6 for v in groups.values()))

    def test_active_coordinator_interval(self):
        groups = interval.read(Path(__file__).with_name("interval.csv"))
        self.assertEqual(len(groups), 18)
        self.assertTrue(all(len(v) == 6 for v in groups.values()))
        with Path(__file__).with_name("interval-preflight.csv").open() as f:
            for item, row in zip(interval.plan(False), csv.DictReader(f), strict=True):
                interval.validate(row, item)

    def test_confirmation_and_lease_schedules(self):
        for name, module in (("lease", lease), ("confirm", confirm)):
            path = Path(__file__).with_name(name + ".csv")
            with self.subTest(name=name), redirect_stdout(StringIO()):
                module.summary(path)

    def test_diagnostic_rejects_out_of_order_events(self):
        with self.assertRaisesRegex(ValueError, "events out of order"):
            lease.diagnostic(["0,0,0,1,2,1,20,10,30"], None)
        with self.assertRaisesRegex(ValueError, "wrong wave or slot"):
            lease.diagnostic(["0,0,1,1,2,1,10,20,30"], None)

    def test_width_plan_and_delayed_polls(self):
        previous = boundaries.study()
        current = boundaries.study(True)
        self.assertEqual(current.versions["before"], previous.versions["after"])
        for name, study, length in (("width", previous, 3132), ("followup", current, 3348)):
            with self.subTest(name=name):
                self.assertEqual(len(list(run.plan(study))), length)
                path = Path(__file__).with_name(name + ".csv")
                with redirect_stdout(StringIO()) as buf:
                    report.report(path, study)
                self.assertEqual(buf.getvalue(), path.with_suffix(".md").read_text())

    def test_reject_missing_delay(self):
        study = boundaries.study()
        path = Path(__file__).with_name("width.csv")
        with path.open(newline="") as f:
            row = next(r for r in csv.DictReader(f) if r["profile"] == "pause128")
        item = next(i for i in run.plan(study) if i["profile"] == "pause128")
        for key in ("p50_ns", "p95_ns", "p99_ns", "p999_ns"):
            row[key] = "500"
        with self.assertRaisesRegex(ValueError, "missing delayed poll"):
            run.validate(row, item, study)

    def test_lone_request_and_costly_repetitions(self):
        study = arrival.study()
        self.assertEqual(study.versions["before"], boundaries.study(True).versions["after"])
        self.assertEqual(len(list(run.plan(study))), 1476)
        path = Path(__file__).with_name("arrival.csv")
        with redirect_stdout(StringIO()) as buf:
            arrival.summary(path, study)
        self.assertEqual(buf.getvalue(), path.with_suffix(".md").read_text())
        with redirect_stdout(StringIO()) as buf:
            arrival.pinned(path)
        self.assertEqual(buf.getvalue(), path.with_name("arrival-pinned.md").read_text())
        with arrival.tails_path(path).open(newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 900)
        with self.assertRaisesRegex(ValueError, "repetition count"):
            arrival.read_tails(rows[:-3], study)
        rows[3], rows[4] = rows[4], rows[3]
        with self.assertRaisesRegex(ValueError, "wrong"):
            arrival.read_tails(rows, study)


if __name__ == "__main__":
    unittest.main()
