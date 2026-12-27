import unittest
from pathlib import Path
from statistics import median
import accounting


class Accounting(unittest.TestCase):
    def test_published_width_example(self):
        folder = Path(__file__).parent / "results"
        probes = list(accounting.read(folder / "probes.jsonl.gz"))

        def rows(case, n, engine):
            result = [r for r in probes if (r["case"], r["n"], r["variant"]) == (case, n, engine)]
            self.assertEqual(sorted(r["rep"] for r in result), list(range(6)))
            return result

        chain = rows("chain", 4, "candidate")
        counts = [[w[0] for w in r["workers"]] for r in chain]
        for record in counts:
            self.assertEqual(len(record), 4)
            self.assertEqual(sum(x > 0 for x in record), 1)
        self.assertEqual(sum(map(sum, counts)), 18_000_048)
        self.assertEqual(round(median(r["cpu_ns"] / 1e9 / r["seconds"] for r in chain), 2), 1.05)
        for engine, expected in (("base", [23.8, 88.7]), ("candidate", [23.9, 89.2])):
            rates = [median(r["ops"] / r["seconds"] for r in rows("cpu", n, engine))
                     for n in (1, 4)]
            self.assertEqual([round(rate/1000, 1) for rate in rates], expected)

    def setUp(self):
        self.codes = {("probes", name): name for name in ("stock", "owner")}
        self.rows = [
            dict(source=accounting.REV, binary_sha256=code, n=1, case="chain", variant=arm,
                 rep=i, ops=10, seconds=2, rounds=10, samples=10, secondary=0, cpu_ns=100,
                 user=3, sys=4, vol=5, invol=6, wall=3, platform="linux", position=(i+pos)%2,
                 host_ticks=100, steal_ticks=i, switches=99, ns=[1,2,3,4])
            for i in range(2) for pos, (arm, code) in enumerate((("base","stock"),("candidate","owner")))]

    def account(self, rows):
        return list(accounting.account("probes", rows, self.codes, (1, (1,), 2)))

    def test_process_fields_are_separate(self):
        result = self.account(self.rows)
        self.assertEqual(len(result), 2)
        for r in result:
            self.assertEqual(r["timed_cpu_ns_op"], 10)
            self.assertEqual(r["process_user_ms"], 3000)
            self.assertEqual(r["rate"], 5)
            self.assertEqual(r["process_voluntary"], 5)
            self.assertEqual(r["positive_steal_windows"], 1)

    def test_missing_or_modified(self):
        for data in (self.rows[:2], [*self.rows, self.rows[0]]):
            with self.assertRaises(ValueError):
                self.account(data)
        for k, value in (("ops", 11), ("binary_sha256","owner"), ("n", 4), ("vol",-1),
                         ("rounds",20),("position",1),("cpu_ns",float("nan"))):
            with self.assertRaises(ValueError):
                self.account([{**self.rows[0],k:value},*self.rows[1:]])

    def test_service_envelope_and_server(self):
        row = dict(self.rows[0], usage=[1000,2000,300,100], count=10, elapsed_ns=100_000_000,
                   driver_cpu_ns=400, p99_ns=12, p999=13)
        stats = accounting.stats(row, True)
        self.assertEqual(stats["server_voluntary"], 300)
        self.assertEqual(stats["server_user_ms"], 1)
        self.assertEqual(stats["client_cpu_ns_op"], 40)
        self.assertEqual(stats["process_user_ms"], 3000)
        self.assertEqual(stats["p999_ns"], 13)

    def test_coterminal_late_peers(self):
        result = accounting.stats(dict(self.rows[0],case="lanes",
                                         lanes=[10,10,10,10,10,30,60,61]), False)
        self.assertEqual(result["slowest_over_median"], 6.1)
        self.assertEqual(result["slow_pairs"], 3)
        self.assertEqual(result["second_ms"], .00006)
