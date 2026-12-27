from collections import Counter
from unittest import TestCase
import gzip
import json

import application
import controls
import edges
import order
import periods
import readiness
from report import HERE, MS, PERIOD, SEEDS, audit, parse, quantiles, windows


def group():
    """A complete six-wave block. Each CPU job spans 3 ns."""
    raw = []
    for cell in range(6):
        ids = list(range(24))
        if cell % 3 == 1:
            ids = ids[12:] + ids[:12]
        elif cell % 3 == 2:
            ids.reverse()
        for pos, task in enumerate(ids):
            raw.append(f"{cell},{cell},{pos},{task},{pos},{pos+2},{pos+5}\n")
        raw.append(f"{cell},{cell},io,3,25,27,30,33\n")
    return "".join(raw).encode()


class WaveTraces(TestCase):
    def test_checked_in_schedule(self):
        self.assertEqual(order.check(HERE / "order"), 12600)
        self.assertEqual(order.two(HERE / "duo"), 10800)

    def test_complete_group(self):
        schedule, waves = parse(group(), groups=1)
        self.assertEqual(len(schedule), 6)
        origin, shape, tally, costs = next(windows(waves))
        self.assertEqual((origin, shape, tally["waves"]), ("outside", "long_first", 1))
        self.assertEqual(costs["short_wait"], [2] * 12)
        self.assertEqual(costs["long_response"], [5] * 12)
        self.assertEqual(costs["reader"], [8])
        self.assertEqual(costs["due_complete"], [36])

    def test_wake_before_write(self):
        raw = group().replace(b"io,3,25,27", b"io,3,25,24", 1)
        self.assertRaisesRegex(ValueError, "read timeline", parse, raw, 1)

    def test_repeated_job(self):
        raw = group().replace(b"0,0,0,0,0,2,5", b"0,0,0,1,0,2,5")
        self.assertRaisesRegex(ValueError, "job IDs", parse, raw, 1)

    def test_backward_job_time(self):
        raw = group().replace(b"0,0,0,0,0,2,5", b"0,0,0,0,0,2,1")
        self.assertRaisesRegex(ValueError, "job timeline", parse, raw, 1)

    def test_mismatched_shuffle(self):
        raw = group().replace(b"2,2,0,23,", b"2,2,0,22,").replace(b"2,2,1,22,", b"2,2,1,23,")
        self.assertRaisesRegex(ValueError, "identical shuffle", parse, raw, 1)

    def test_extra_wave(self):
        self.assertRaisesRegex(ValueError, "trailing data", parse, group() * 2, 1)

    def test_overrun_across_origins(self):
        _, rows = parse(group(), 1)
        a = (2, rows[2][1], 0, 25, 27, 30, PERIOD+1)
        b = (3, rows[3][1], MS+1, 25, 27, 30, 33)
        c = (4, rows[4][1], MS+1, 25, 27, 30, 33)
        results = list(windows([a, b, c]))
        self.assertEqual([x[2]["submit_over_ms"] for x in results], [False, True, True])
        self.assertEqual([x[2]["without_prior_overrun"] for x in results], [False, False, True])

    def test_last_job_can_outlast_reader(self):
        _, rows = parse(group(), 1)
        row = list(rows[0])
        row[1][3] = (3, 3, 5, 100 * MS)
        _, _, tally, costs = next(windows([row]))
        self.assertTrue(tally["overran_period"])
        self.assertFalse(tally["reader_over_ms"])
        self.assertEqual(costs["complete"], [100 * MS])

    def test_nearest_rank(self):
        self.assertEqual(quantiles(range(1, 481)),
                         {"p50": 240, "p95": 456, "p99": 476, "p999": 480, "max": 480})

    def test_balanced_order(self):
        for planner, count in ((readiness, 6), (application, 8)):
            jobs = list(planner.plan(SEEDS))
            self.assertEqual(len(jobs), count * len(planner.ARMS))
            cells = Counter((arm, position) for _, _, position, arm in jobs)
            self.assertEqual(len(cells), len(planner.ARMS)**2)
            self.assertEqual(set(cells.values()), {2})

    def test_protect_input(self):
        self.assertRaisesRegex(ValueError, "client", application.edit, "changed", "reader")

    def test_replay(self):
        audit(HERE / "original", "original")

    def test_placement(self):
        audit(HERE / "application", "application")
        periods.replay(HERE)
        edges.replay(HERE)

    def test_rebuilt_executables(self):
        manifest = {k: h for h, k in (s.split() for s in
                    (HERE / "rebuilt.sha256").read_text().splitlines())}
        self.assertEqual(len(set(manifest.values())), 15)
        for study in ["original", "application"]:
            for line in (HERE / study / "log.jsonl").read_text().splitlines():
                record = json.loads(line)
                self.assertEqual(record["binary"], manifest["wait-" + record["arm"]])
        with gzip.open(HERE / "controls.jsonl.gz", "rt") as stream:
            for record in map(json.loads, stream):
                self.assertEqual(record["binary_sha256"], manifest["probe-" + record["arm"]])

    def test_starts_at_the_interval_ends_are_excluded(self):
        _, rows = parse(group(), 1)
        tasks = rows[0][1]
        _, _, code, counts = edges.classify((0, tasks, 0, 2, 2, 14, 14))
        self.assertEqual(code, "SL")
        self.assertFalse(counts["twelve_starts"])
        _, _, _, counts = edges.classify((0, tasks, 0, 2, 2, 15, 15))
        self.assertTrue(counts["twelve_starts"])

    def test_endpoint_coverage_counts_overlaps_once(self):
        self.assertEqual(edges.coverage((0, 9), (7, 15), 2, 14), 12)
        self.assertEqual(edges.coverage((1, 4), (9, 16), 2, 14), 7)
        self.assertEqual(edges.coverage((1, 2), (14, 15), 2, 14), 0)
        self.assertEqual(edges.coverage((2, 12), (4, 9), 7, 10), 3)

    def test_process_max_is_not_a_wave_count(self):
        _, rows = parse(group(), 1)
        waves = []
        for i, end in enumerate((PERIOD, 2*PERIOD, 2*PERIOD+1, 3*PERIOD)):
            waves.append((i, rows[i][1], 0, 25, 27, 30, end))
        out = periods.counts(waves)
        self.assertEqual((out["max_index"], out["max_origin"]), (3, "worker"))
        self.assertEqual((out["waves_over_1"], out["max_over_1"]), (3, 1))
        self.assertEqual((out["waves_over_2"], out["max_over_2"]), (2, 1))
        self.assertEqual((out["waves_over_3"], out["max_over_3"]), (0, 0))
        self.assertEqual(out["past_next_due_max_ns"], 2*PERIOD)


class Controls(TestCase):
    def setUp(self):
        with gzip.open(HERE / "controls.jsonl.gz", "rt") as stream:
            self.rows = list(map(json.loads, stream))

    def test_saved_results(self):
        controls.run(HERE, False, None)

    def test_wrong_binary(self):
        self.rows[-1]["binary_sha256"] = "0" * 64
        self.assertRaisesRegex(ValueError, "executable", controls.validate, self.rows)

    def test_missing_pair(self):
        self.assertRaises(ValueError, controls.validate, self.rows[:-2])

    def test_wrong_count(self):
        self.rows[7]["ops"] -= 1
        self.assertRaisesRegex(ValueError, "work", controls.validate, self.rows)

    def test_changed_order(self):
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        self.assertRaisesRegex(ValueError, "control order", controls.validate, self.rows)

    def test_incomplete_worker_accounting(self):
        self.rows[3]["workers"].pop()
        self.assertRaisesRegex(ValueError, "workers", controls.validate, self.rows)
