"""Check plan balance, work identities, traces and the caller handshake."""

from collections import Counter, defaultdict
import csv
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest

import modes
import native
import parking_model
import plans
import pools
import replay
import score


class Comparisons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hashes = score.binaries(score.HERE)
        cls.rows = {name: score.load(score.HERE, name, cls.hashes) for name in plans.LABELS}

    def test_build_substitution_leaves_the_client_unchanged(self):
        source = score.HERE.parent / "admission/requests.rs"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "client.rs"
            modes.prepare(source, path)
            self.assertEqual(
                source.read_bytes().split(b"fn main()")[0], path.read_bytes().split(b"fn main()")[0]
            )
            with self.assertRaises(ValueError):
                modes.prepare(path, path)

    def test_grid(self):
        self.assertEqual(sum(map(len, self.rows.values())), 6084)
        self.assertEqual(
            sum(int(r["jobs"]) for data in self.rows.values() for r in data), 548951040
        )
        for name, labels in plans.LABELS.items():
            counts = defaultdict(Counter)
            for row in self.rows[name]:
                key = tuple(row[k] for k in labels)
                counts[key, score.label(name, row)][row["position"]] += 1
            for count in counts.values():
                if name == "post":
                    self.assertEqual(sorted(count.values()), [3, 3, 4, 6])
                else:
                    self.assertEqual(len(set(count.values())), 1, name)

    def test_rebuild_checks_reports_and_executable_identity(self):
        with TemporaryDirectory() as temp:
            root = copytree(score.HERE / "rebuild", Path(temp) / "second")
            replay.check_rebuild(root)
            for name in ("checksums.sha256", "pool.csv.gz", "long-pairs.csv", "wait.sha256"):
                file = root / name
                original = file.read_bytes()
                if name == "checksums.sha256":
                    changed = original.split(b"\n", 1)[1]
                elif name == "wait.sha256":
                    # A valid SHA-256, but no longer the same executable as the first build.
                    changed = b"0" * 64 + original[64:]
                else:
                    changed = original[:-1]
                file.write_bytes(changed)
                with self.subTest(name=name), self.assertRaises(ValueError):
                    replay.check_rebuild(root)
                file.write_bytes(original)

    def test_standalone_rejects_tokio_and_a_changed_report(self):
        with TemporaryDirectory() as temp:
            root = copytree(score.HERE / "native", Path(temp) / "consumer")
            for name, extra in (("both.txt", b"tokio v1.55.0\n"), ("wait-pairs.csv", b"\n")):
                file = root / name
                original = file.read_bytes()
                file.write_bytes(original + extra)
                with self.subTest(name=name), self.assertRaises(ValueError):
                    native.verify(root)
                file.write_bytes(original)

    def test_corrupt_rows(self):
        for name, rows in self.rows.items():
            for key in (
                "checksum",
                "jobs",
                "block",
                "wall_ns",
                "position",
                "involuntary",
                "steal_ticks",
            ):
                with self.subTest(name=name, field=key), self.assertRaises(ValueError):
                    score.validate(name, next(plans.plan(name)), dict(rows[0], **{key: "-1"}))

    def test_wrong_worker_count_or_stock_move(self):
        for r, spec in zip(self.rows["pool"], plans.plan("pool"), strict=True):
            with self.assertRaises(ValueError):
                score.validate("pool", spec, dict(r, workers="100"))
            if spec["engine"] == "tokio":
                with self.assertRaises(ValueError):
                    score.validate("pool", spec, dict(r, moves="0"))

    def test_pool_comparisons(self):
        rows = list(pools.compare(self.rows["pool"]))
        self.assertEqual(len(rows), 2 * 7 * 3 * 3)
        for row in rows:
            self.assertIn(row["verdict"], ("win", "other", "loss"))
            self.assertIn(row["omissions_same"], range(7))
            self.assertIn(row["pairs_same"], range(7))
            if row["reference"] == "tokio":
                self.assertEqual(row["before_moves"], "")
                self.assertEqual(row["before_parks"], "")
        with self.assertRaises(ValueError):
            list(pools.compare(self.rows["pool"][:-1]))
        with self.assertRaises(ValueError):
            list(pools.compare(self.rows["pool"] * 2))

    def test_wrong_waiter_count(self):
        with self.assertRaises(ValueError):
            score.validate(
                "wait", next(plans.plan("wait")), dict(self.rows["wait"][0], waiters="5")
            )

    def test_wrong_binary_and_missing_last_block(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for rows in (self.rows["post"][:-12], self.rows["post"][1:] + self.rows["post"][:1]):
                (root / "post.csv").write_bytes(score.table(rows))
                with self.assertRaises(ValueError):
                    score.load(root, "post", self.hashes)
        wrong = dict(self.hashes)
        wrong["base"], wrong["both"] = wrong["both"], wrong["base"]
        with self.assertRaises(ValueError):
            score.load(score.HERE, "turn", wrong)

    def test_repeated_arms_use_identical_code(self):
        for name in ("requests", "paired-requests", "post", "balanced"):
            hashes = defaultdict(set)
            for row in self.rows[name]:
                hashes[score.label(name, row)].add(row["binary"])
            self.assertEqual(hashes["old"], hashes["repeat"])
            self.assertNotEqual(hashes["old"], hashes["sole"])

    def test_whole_process_traces(self):
        for group, n in (("kernel", 24), ("calls", 18)):
            commands = list(replay.trace_plan(score.HERE, group, self.rows))
            with (score.HERE / (group + ".csv")).open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(commands), n)
            replay.validate_traces(rows, commands)
            with self.assertRaises(ValueError):
                replay.validate_traces(rows[:-1], commands)
            for key in ("binary", "polls", "total", "futex"):
                changed = [dict(rows[0], **{key: "-1"}), *rows[1:]]
                with self.assertRaises(ValueError):
                    replay.validate_traces(changed, commands)

    def test_current_handshake(self):
        count, missed = parking_model.explore()
        self.assertGreater(count, 500)
        self.assertIsNone(missed)

    def test_missed_wake_controls(self):
        for variant in parking_model.MUTATIONS:
            with self.subTest(variant=variant):
                self.assertTrue(parking_model.explore(variant)[1])


if __name__ == "__main__":
    unittest.main()
