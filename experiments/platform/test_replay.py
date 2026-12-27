"""Use the retained data to check both replay and rejection of damaged runs."""
import csv
import json
from pathlib import Path
import tempfile
from itertools import permutations
from collections import Counter
import unittest
from unittest.mock import patch

import audit_runs as audit
import consistency
import intervals
import waves

INTEL = audit.HERE / "results" / "intel"
PILOT = audit.HERE / "results" / "pilot" / "waves.csv"


class Platform(unittest.TestCase):
    def test_complete(self):
        for host in audit.PUBLISHED:
            with self.subTest(host=host):
                folder = audit.HERE / "results" / host
                rows = list(audit.analyze(folder, host, "summary"))
                self.assertEqual(len(rows), 6)
                self.assertEqual({s["placement"] for s in rows}, {"open", "pinned"})
                for s in rows:
                    self.assertEqual(s["win"] + s["other"] + s["loss"], 21)
                    self.assertLessEqual(s["stable_wins"], s["win"])
                    self.assertLessEqual(s["unanimous"], s["win"])
                    self.assertLessEqual(s["win"], s["favorable"])

    def test_changed_mask_in_otherwise_valid_width_control(self):
        folder = audit.HERE / "results" / "arm"
        groups = waves.read(folder / "waves.csv")
        for cell, rows in groups.items():
            for row in rows:
                row["mask"] = ",".join(str(i+1) for i in range(cell[0]))
        with self.assertRaisesRegex(ValueError, "placement"):
            audit.controls_identity(folder, "waves", groups)

    def test_rejects_reversed_default_and_experimental_binaries(self):
        folder = audit.HERE / "results" / "arm"
        groups = waves.read(folder / "waves.csv")
        path = folder / "waves.txt"
        read = type(path).read_text
        reverse = "\n".join(reversed(path.read_text().splitlines()))
        with patch.object(type(path), "read_text", lambda p: reverse if p == path else read(p)):
            with self.assertRaisesRegex(ValueError, "default executable"):
                audit.controls_identity(folder, "waves", groups)

    def test_complete_order_removed(self):
        truncated = audit.read(INTEL / "all.csv")[:-63]
        with patch.object(audit, "read", return_value=truncated):
            with self.assertRaisesRegex(ValueError, "trial count"):
                audit.matrix(INTEL, "open")

    def test_valid_rows_but_reordered(self):
        rows = audit.read(INTEL / "all.csv")
        rows[:3], rows[3:6] = rows[3:6], rows[:3]
        with patch.object(audit, "read", return_value=rows):
            with self.assertRaisesRegex(ValueError, "process order"):
                audit.matrix(INTEL, "open")

    def test_second_smt_thread(self):
        path = INTEL / "affinity.txt"
        original = path.read_text()
        other = original.replace("1 0\n", "1 16\n")
        self.assertNotEqual(original, other)
        read = type(path).read_text
        with patch.object(type(path), "read_text", lambda p: other if p == path else read(p)):
            with self.assertRaisesRegex(ValueError, "first hardware thread"):
                audit.topology("intel", INTEL)

    def test_nearest_rank_when_jobs_divides_evenly(self):
        rows = [r for r in audit.injection(audit.matrix(INTEL, "pinned"))
                if r["cpus"] == "8" and r["engine"] == "unslow1"]
        self.assertEqual([r["min_waves_at_p50"] for r in rows], [513] * 6)
        self.assertEqual(min(r["min_original_at_p50"] for r in rows), 55397)
        self.assertEqual([r["min_no_export_at_p50"] for r in rows], [0, 0, 0, 3, 16, 12])
        self.assertEqual([r["min_jobs_without_export_at_p50"] for r in rows],
                         [0, 0, 0, 257, 1921, 1409])

    def test_injection_bound_counts_overlapping_thresholds_once(self):
        row = next(r for r in audit.read(INTEL / "all.csv")
                   if r["profile"] == "inject" and r["engine"] == "unslow1")
        row.update(wall_ns="10000", width="2", jobs="6", polls="6", cross_edges="6",
                   p50_ns="300", p95_ns="500", p99_ns="500", p999_ns="500", max_ns="500",
                   moves="0", batches="0")
        result, = audit.injection([row])
        self.assertEqual(result["min_waves_at_p50"], 2)
        self.assertEqual(result["min_wave_wall_pct"], 8.0)
        row["wall_ns"] = "799"
        with self.assertRaisesRegex(ValueError, "wave spans exceed"):
            list(audit.injection([row]))

    def test_different_processor(self):
        with self.assertRaisesRegex(ValueError, "architecture"):
            audit.topology("arm", INTEL)

    def test_incorrect_switch_count(self):
        row = audit.read(INTEL / "all.csv")[0]
        row["involuntary"] = str(1 + int(row["involuntary"]))
        with self.assertRaisesRegex(ValueError, "switch total"):
            audit.check_usage(row)

    def test_rescue_cannot_exceed_rounds(self):
        rows = audit.read(INTEL / "rescue.csv")
        rows[0]["before_fuse"] = "101"
        with patch.object(audit, "read", return_value=rows):
            with self.assertRaisesRegex(ValueError, "impossible rescue"):
                audit.controls(INTEL)

    def test_static_symbol_must_be_unique(self):
        rows = audit.read(INTEL / "native.csv")
        with patch.object(audit, "read", return_value=rows + rows[:1]):
            with self.assertRaisesRegex(ValueError, "multiple bodies"):
                list(audit.assembly(INTEL))


class Widths(unittest.TestCase):
    def test_full_replay(self):
        cells = waves.read(PILOT)
        self.assertEqual(len(cells), 72)
        self.assertEqual(sum(map(len, cells.values())), 432)

    def test_order_balanced_per_width(self):
        orders = {}
        for trial, pos, variant, cpus, width in waves.plan():
            arms = orders.setdefault((cpus, width), [[] for _ in range(6)])[trial]
            self.assertEqual(pos, len(arms))
            arms.append(variant)
        self.assertEqual(set(orders), set(waves.CELLS))
        for group in orders.values():
            self.assertCountEqual(map(tuple, group), permutations(waves.ARMS))

    def test_corrupted(self):
        with PILOT.open() as f:
            row = next(csv.DictReader(f))
        spec = next(waves.plan())
        for key, bad in [("mask", row["mask"] + ",0"), ("checksum", "0"),
                         ("cross_edges", "1"), ("width", "7"), ("workers", "0"),
                         ("polls", "100000"), ("variant", "half"), ("jobs_sec", "1"),
                         ("cores", "0"), ("steal_ticks", "999999")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                waves.validate(dict(row, **{key: bad}), spec)


class Coordinator(unittest.TestCase):
    def test_interval_replay(self):
        rows = intervals.read(PILOT.with_name("intervals.csv"))
        self.assertEqual(len(rows), 24)
        self.assertEqual(sum(map(len, rows.values())), 144)

    def test_all_positions_and_immediate_predecessors_balanced(self):
        for case in intervals.CASES:
            trials = [[] for _ in range(6)]
            for t, pos, n, engine, threshold, interval in intervals.plan():
                if case == (n, engine):
                    self.assertEqual(pos, len(trials[t]))
                    trials[t].append((threshold, interval))
            for trial in trials:
                self.assertCountEqual(trial, intervals.ARMS)
            for position in zip(*trials, strict=True):
                self.assertCountEqual(position, intervals.ARMS)
            pairs = Counter(pair for trial in trials for pair in zip(trial, trial[1:]))
            self.assertEqual(pairs, Counter(permutations(intervals.ARMS, 2)))

    def test_injection_profile_stays_matched(self):
        row = next(x for x in audit.read(INTEL / "pinned-8.csv")
                   if x["engine"] == "unslow1" and x["profile"] == "inject")
        row.update(mask="0,1,2,3,4,5,6,7", trial="0", position="0",
                   threshold="32", interval_us="250")
        spec = 0, 0, 8, "unslow1", 32, 250
        intervals.validate(row, spec)
        for k, value in (("interval_us", 100), ("threshold", 64), ("budget", "4"),
                         ("polls", 200000), ("resume_changes", 1), ("width", "129")):
            with self.subTest(key=k), self.assertRaises(ValueError):
                intervals.validate(dict(row, **{k: value}), spec)


class Agreement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = list(consistency.detail())

    def test_all_host_triples(self):
        rows = list(consistency.align(reversed(self.rows)))
        self.assertEqual(len(rows), 126)
        for row in rows:
            if row["common"] == "mixed":
                self.assertFalse(row["stable"] or row["unanimous"])
        chains = [r for r in rows if r["reference"] == "tokio" and r["case"] == "chain"
                  and r["cpus"] in (4, 8)]
        self.assertEqual(len(chains), 8)
        self.assertTrue(all(r["common"] == "win" and r["unanimous"] for r in chains))

    def test_cannot_replace_a_host_or_placement(self):
        for k, v in [("host", "amd"), ("placement", "pinned")]:
            rows = [dict(self.rows[0], **{k: v}), *self.rows[1:]]
            with self.subTest(key=k), self.assertRaisesRegex(ValueError, "duplicate"):
                list(consistency.align(rows))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            list(consistency.align(self.rows[1:]))

    def test_order_omission_is_separate_from_six_individual_pairs(self):
        # All three hosts keep the same aggregate verdict, but one loses
        # consistency on individual trials and the other on omissions.
        for key, expected in [("repeats", (0, 1)), ("omissions", (1, 0))]:
            a = [dict(r, repeats=6, omissions=6) for r in self.rows]
            first = next(r for r in a if r["host"] == "amd" and r["case"] == "chain"
                         and r["cpus"] == 8 and r["reference"] == "tokio")
            first[key] -= 1
            row, = [r for r in consistency.align(a)
                    if all(r[k] == first[k] for k in ("placement", "case", "cpus",
                                                       "reference", "engine"))]
            self.assertEqual((row["unanimous"], row["stable"]), expected)

    def tamper(self, edit, reason):
        src = audit.HERE / "results" / "amd"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = src / "revisions.jsonl"
            lines = list(map(json.loads, path.read_text().splitlines()))
            edit(lines)
            (folder / path.name).write_text("".join(json.dumps(r) + "\n" for r in lines))
            (folder / "affinity.txt").write_bytes((src / "affinity.txt").read_bytes())
            with self.assertRaisesRegex(ValueError, reason):
                audit.lab_results(folder)

    def test_wrong_revision_order(self):
        self.tamper(lambda a: a[1]["order"].reverse(), "revision order")

    def test_changed_placement(self):
        self.tamper(lambda a: a[0]["host"].update(affinity=[0, 1, 2, 8]), "lab placement")

    def test_runtime_source_swapped(self):
        def swap(a):
            builds = a[0]["builds"]
            builds["after"]["source"]["src/scheduler.rs"] = builds["base"]["source"]["src/scheduler.rs"]
        self.tamper(swap, "lab source hashes")

    def test_identical_changes_to_both_applications(self):
        def change(a):
            for build in a[0]["builds"].values():
                build["source"]["regression/Cargo.lock"] = "0" * 64
        self.tamper(change, "lab source hashes")

    def test_dropped_trial(self):
        self.tamper(lambda a: a.pop(), "shorter|longer")


if __name__ == "__main__":
    unittest.main()
