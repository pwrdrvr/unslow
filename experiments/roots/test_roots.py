from collections import Counter
import csv
import gzip
from pathlib import Path
from unittest import TestCase

import calls
import compare_roots as roots
import root_wait as wait


HERE = Path(__file__).resolve().parent


class Orders(TestCase):
    def test_wait_crosses_both_choices_at_both_positions(self):
        rows = list(wait.plan(range(8)))
        keys = Counter((r["arm"], r["pos"]) for r in rows)
        self.assertEqual(len(rows), 32)
        self.assertEqual(len(keys), 16)
        self.assertEqual(set(keys.values()), {2})
        self.assertEqual(set(wait.ARMS.values()),
                         {(16, False), (16, True), (32, False), (32, True)})

    def test_fixed_work_order(self):
        plan = [row for i in range(6) for row in roots.plan(i)]
        keys = Counter((r["profile"], r["budget"], r["pool"], r["arm"], r["position"])
                       for r in plan)
        self.assertEqual(len(keys), 1440)
        self.assertEqual(set(keys.values()), {1})
        precedes = Counter((a, b) for row in roots.ORDERS for a, b in zip(row, row[1:]))
        self.assertEqual(len(precedes), 30)
        self.assertEqual(set(precedes.values()), {1})

    def test_arguments(self):
        for arm, (depth, group) in wait.ARMS.items():
            args = wait.env(arm)
            self.assertEqual(args["UNSLOW_DEPTH"], str(depth))
            self.assertEqual(args["UNSLOW_BATCH"], str(group).lower())


class Rows(TestCase):
    def setUp(self):
        with gzip.open(HERE / "roots.csv.gz", "rt") as f:
            self.data = list(csv.DictReader(f))

    def test_fixed_work(self):
        roots.replay(HERE, False)
        calls.check(HERE, self.data)

    def test_wrong_binary(self):
        self.data[6]["binary"] = "0" * 64
        self.assertRaisesRegex(ValueError, "changed executable", roots.validate, self.data)

    def test_wrong_count(self):
        self.data[0]["jobs"] = "0"
        self.assertRaises(ValueError, roots.validate, self.data)

    def test_wrong_checksum(self):
        self.data[0]["checksum"] = "999"
        self.assertRaisesRegex(ValueError, "checksum", roots.validate, self.data)

    def test_incomplete_pair(self):
        self.assertRaises(ValueError, roots.validate, self.data[:-1])

    def test_duplicate_slot(self):
        self.data[1] = self.data[0]
        self.assertRaises(ValueError, roots.validate, self.data)

    def test_switches(self):
        n = int(self.data[0]["switches"])
        self.data[0]["switches"] = str(n + 1)
        self.assertRaisesRegex(ValueError, "switch accounting", roots.validate, self.data)

    def test_moves(self):
        for r in self.data:
            if r["engine"] != "tokio":
                r["stall_moves"] = str(int(r["stall_moves"]) + 1)
                break
        self.assertRaisesRegex(ValueError, "move count", roots.validate, self.data)


class Timestamps(TestCase):
    def test_replay(self):
        import sys
        tools = HERE.parents[1] / "compat/tokio"
        sys.path.insert(0, str(tools / "readiness"))
        wait.replay(HERE / "waves", False, None)

class Costs(TestCase):
    def setUp(self):
        roots.extra_profiles()
        with gzip.open(HERE / "costs.csv.gz", "rt") as f:
            self.data = list(csv.DictReader(f))

    def test_work(self):
        roots.replay(HERE, False, costs=True)
        ids = Counter((r["budget"], r["pool"], r["rounds"], r["width"], r["arm"],
                       r["position"]) for r in self.data)
        self.assertEqual(len(ids), 1152)
        self.assertEqual(set(ids.values()), {1})

    def test_reject_different_arithmetic(self):
        row = next(r for r in self.data if r["profile"] == "heavy128")
        row["checksum"] = str(roots.CHECKSUMS["huge128"])
        self.assertRaisesRegex(ValueError, "wrong heavy128 checksum", roots.validate,
                               self.data, True)

    def test_reject_changed_order(self):
        self.data[-1], self.data[-2] = self.data[-2], self.data[-1]
        self.assertRaisesRegex(ValueError, "wrong position", roots.validate, self.data, True)

    def test_controls_cannot_substitute_for_original(self):
        self.assertRaises(ValueError, roots.validate, self.data)


class Links(TestCase):
    def test_same_programs(self):
        import audit
        audit.binaries()
        audit.parity()
        self.assertEqual(roots.table(list(audit.details())),
                         (HERE / "waves/breakdown.csv").read_bytes())

    def test_setup_only(self):
        from tempfile import TemporaryDirectory
        import setup as app
        original = HERE.parents[1] / "examples" / "compare.rs"
        # Later changes to main do not change the study's archived source.
        from hashlib import sha256
        if sha256(original.read_bytes()).hexdigest() != app.BENCH:
            self.skipTest("use the version identified in build.sh")
        with TemporaryDirectory() as t:
            root = Path(t)
            folder = root / "examples"
            folder.mkdir()
            path = folder / "compare.rs"
            path.write_bytes(original.read_bytes())
            app.stage_compare(root)
            generated = (folder / "root_compare.rs").read_text()
            self.assertEqual(generated.count(app.ARGS), 1)
            self.assertEqual(generated.replace(app.ARGS, ""), original.read_text())
            path.write_bytes(path.read_bytes() + b"\n")
            self.assertRaisesRegex(ValueError, "input changed", app.stage_compare, root)


class Defaults(TestCase):
    def test_positions(self):
        import defaults
        plan = [r for i in range(defaults.BLOCKS) for r in defaults.plan(i)]
        self.assertEqual(len(plan), 576)
        counts = Counter((r["profile"], r["budget"], r["arm"], r["position"]) for r in plan)
        self.assertEqual(set(counts.values()), {3})

    def test_repeat_is_identical_binary(self):
        import defaults
        defaults.replay(HERE, False)
        with gzip.open(HERE / "defaults.csv.gz", "rt") as f:
            rows = list(csv.DictReader(f))
        r = next(r for r in rows if r["arm"] == "repeat")
        r["binary"] = "f" * 64
        self.assertRaisesRegex(ValueError, "different repeat", defaults.validate, rows)
