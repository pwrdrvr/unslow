import unittest

import width
from exposure import describe, paired, sample, selected, study


class Exposure(unittest.TestCase):
    def setUp(self):
        self.codes = {("probes", "stock"): "a", ("probes", "owner"): "b"}
        self.data = [
            dict(case="chain", n=4, cpu_ns=1000 if i == 0 else 600,
                 seconds=.000002 if i == 0 else .000001, ns=[100, 200, 300, 400],
                 variant=("base", "candidate")[i], rep=r, ops=10, samples=10, secondary=0,
                 rounds=10, position=(r+i) % 2, binary_sha256="ab"[i], source=study.REV,
                 host_ticks=100, steal_ticks=s)
            for r, counts in enumerate(((0, 0), (0, 1), (1, 2), (0, 2)))
            for i, s in enumerate(counts)
        ]

    def group(self):
        [(_, values)] = paired("probes", self.data, self.codes, 1, 4)
        return values

    def test_remove_entire_pairs(self):
        raw = self.group()
        clean = list(selected("zero_ticks", raw))
        cutoff = list(selected("at_most_1pct", raw))
        self.assertEqual((len(raw), len(cutoff), len(clean)), (4, 2, 1))
        self.assertEqual(sum(v[0] for v in cutoff), 1)
        totals = describe("repeat", "probes", "chain", 4, "all", raw)
        self.assertEqual((totals["cpu_change_pct"], totals["wall_change_pct"]), (-40, -50))
        self.assertEqual((totals["steal_ticks"], totals["host_ticks"]), (6, 800))
        self.assertEqual(totals["cpu_wall_pairs_at_least_5pct_lower"], 4)

    def test_empty_is_unobserved(self):
        r = describe("repeat", "probes", "chain", 4, "zero_ticks", [])
        self.assertEqual((r["pairs"], r["cpu_change_pct"]), (0, ""))

    def test_missing_and_duplicate(self):
        last = self.data.pop()
        with self.assertRaisesRegex(ValueError, "partial"):
            self.group()
        self.data.extend((last, last))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.group()

    def test_identity_and_work(self):
        for field, value, why in (("position", 1, "positions"), ("ops", 11, "unmatched"),
                                  ("host_ticks", 0, "counter"), ("binary_sha256", "b", "link")):
            with self.subTest(field=field):
                old = self.data[0][field]
                self.data[0][field] = value
                with self.assertRaisesRegex(ValueError, why):
                    self.group()
                self.data[0][field] = old

    def test_http_process_split(self):
        server = dict(count=4, p50_ns=50, p99_ns=100, p999=200, elapsed_ns=400,
                      cpu_ns=80, driver_cpu_ns=120, position=0, host_ticks=20, steal_ticks=0)
        alt = dict(server, cpu_ns=40, driver_cpu_ns=160, position=1)
        _, _, changes = sample("http", server, alt)
        self.assertEqual((changes["cpu"], changes["combined_cpu"]), (-50, 0))

    def test_idle_has_no_wall_comparison(self):
        for row in self.data:
            row.update(case="idle", ns=[])
        raw = self.group()
        self.assertEqual(set(raw[0][-1]), {"cpu"})



class WorkerMetrics(unittest.TestCase):
    def worker(self, count):
        return [count] + [0]*9

    def test_empty_and_participating(self):
        for counts, want in (((0, 0, 0), (0, 0, None)), ((0, 9, 0), (1, 9, 1.0)),
                             ((3, 1, 2), (3, 6, .5))):
            r = {"n": 3, "workers": [self.worker(c) for c in counts]}
            self.assertEqual(width.placement(r), want)

    def test_missing_slot(self):
        with self.assertRaisesRegex(ValueError, "worker"):
            width.placement({"n": 2, "workers": [self.worker(1)]})
