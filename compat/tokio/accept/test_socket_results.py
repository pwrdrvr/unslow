from collections import Counter
import unittest

from run import ARMS, MODES, schedule
from replay import effects, verify


class Sockets(unittest.TestCase):
    def setUp(self):
        self.meta = dict(engine=dict(zip(ARMS, ("0"*64, "1"*64))), source="body")
        self.rows = [
            dict(count=1024, mode=m, seq=s, tw_before=0, tw_after=0, held=h, wall_ns=9_000_000, user_us=2500, sys_us=700,
                 switches=5, voluntary=4, involuntary=1, p50_ns=4000, p99_ns=5000,
                 p999_ns=5600, max_ns=6800, yields=0, ten_yields=0, max_yields=0,
                 rep=i, position=p, arm=a, source="body", binary=self.meta["engine"][a],
                 steal=0, ticks=20)
            for s, (i, h, m, p, a) in enumerate(schedule(24))
        ]

    def check(self):
        return verify(self.rows, self.meta, "body")

    def test_balance(self):
        self.assertEqual(len(self.check()), 384)
        assignments = [r for r in self.rows if not r["held"] and not r["position"]]
        self.assertEqual(len({tuple(row["mode"] for row in assignments[i:i+4])
                              for i in range(0, len(assignments), 4)}), 24)
        for field in ("arm", "held"):
            counts = Counter((row["mode"], j//2 % 4, (j//8 % 2 if field == "held" else row["position"]))
                             for j, row in enumerate(self.rows)
                             if (row["arm"] == "tokio" and row["held"] == 0))
            self.assertEqual((len(counts), set(counts.values())), (32, {3}))

    def test_truncated_or_overwritten(self):
        row = self.rows.pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.check()
        self.rows.insert(0, row)
        with self.assertRaisesRegex(ValueError, "order|bind address"):
            self.check()

    def test_other_engine(self):
        self.rows[0]["binary"] = self.rows[1]["binary"]
        with self.assertRaisesRegex(ValueError, "identity"):
            self.check()

    def test_batch_limits(self):
        self.rows[48]["tw_before"] = 7000
        with self.assertRaisesRegex(ValueError, "batch headroom"):
            self.check()
        self.rows[48]["tw_before"] = 0
        self.rows[-1]["tw_after"] = 59000
        with self.assertRaisesRegex(ValueError, "socket cap"):
            self.check()

    def test_driver_yields(self):
        row = next(x for x in self.rows if x["mode"] != "yield")
        row.update(yields=3, max_yields=2)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            self.check()

    def test_ten(self):
        row = next(x for x in self.rows if x["mode"] == "yield")
        row.update(yields=20, ten_yields=2, max_yields=10)
        self.check()
        row["max_yields"] = 11
        with self.assertRaisesRegex(ValueError, "bounds"):
            self.check()

    def test_accounting_and_order(self):
        for key, value, problem in [("switches", 2, "accounting"), ("steal", 21, "guest"),
                                    ("user_us", -1, "integer"), ("p99_ns", 5601, "duration")]:
            with self.subTest(key=key):
                old = self.rows[-1][key]
                self.rows[-1][key] = value
                with self.assertRaisesRegex(ValueError, problem):
                    self.check()
                self.rows[-1][key] = old

    def test_paired_ratios(self):
        for r in self.rows:
            if r["held"] == 0 and r["mode"] == "notify":
                r["user_us"] = 900 if r["arm"] == "unslow" else 2500
        lines = list(effects(self.check(), 24))
        self.assertEqual(len(lines), 2 * (len(MODES) + 2 * (len(MODES) - 1)) * 9)
        cpu, = [r for r in lines if r["held"] == 0 and r["baseline"] == "notify-tokio"
                and r["metric"] == "cpu_us"]
        self.assertEqual((cpu["shift_pct"], cpu["fewer"], cpu["pairs"]), (-50, 24, 24))
