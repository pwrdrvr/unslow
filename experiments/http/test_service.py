"""Service schedule, reply invariants and scoring at equal demand."""

from collections import Counter, defaultdict
from itertools import pairwise, permutations
from pathlib import Path
import tempfile
import unittest

import report
import run
import screen
from wide import effects, plan, service, transfers


def fake(s):
    n = s["jobs"]
    rate = s["qps"] or 200000
    elapsed = n * 10**9 // rate
    work = 8 if s["arm"] in "UH" else 10
    costs = dict(user_us=work * n, sys_us=n, switches=n)
    return dict(
        spec=s,
        masks=plan.masks([[i] for i in range(32)], "split"),
        web=costs,
        catalog=costs,
        steal=0,
        load=dict(
            jobs=n,
            elapsed_ns=elapsed,
            process_ns=elapsed + 1,
            received=n * 71,
            errors=0,
            status=200,
            costs=costs,
            p99_ns=900,
            p999_ns=1000,
        ),
    )


class ServicePlan(unittest.TestCase):
    def test_cross_order(self):
        schedules = []
        for seed in service.SEEDS:
            specs = list(service.cases(seed))
            schedules.append([(s["arm"], s["case"]) for s in specs])
            self.assertEqual(len(specs), 192)
            orders = defaultdict(lambda: defaultdict(list))
            for s in specs:
                self.assertEqual((s["lanes"], s["workers"], s["client"]), (128, 16, "oha"))
                self.assertEqual(s["server"], plan.ENGINES[s["arm"]])
                self.assertEqual(s["panel"], "split")
                self.assertEqual(s["stage"], "traffic")
                self.assertIn((s["jobs"], s["qps"]), [(32768, 50000), (65536, 125000), (131072, 0)])
                order = orders[s["qps"]][s["block"]]
                self.assertEqual(s["position"], len(order))
                order.append((s["arm"], s["route"]))
            self.assertEqual(len(orders), 3)
            for blocks in orders.values():
                self.assertEqual(len(blocks), 8)
                for column in zip(*blocks.values(), strict=True):
                    self.assertCountEqual(column, service.ARMS)
                self.assertEqual(
                    Counter(p for order in blocks.values() for p in pairwise(order)),
                    Counter(permutations(service.ARMS, 2)),
                )
        self.assertNotEqual(*schedules)

    def test_same_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            bodies = {
                run.body_file(Path(tmp), s).read_bytes() for s in service.cases(service.SEEDS[0])
            }
        self.assertEqual(bodies, {run.make_order(0)[0]})

    def test_paced_and_full(self):
        rows = [fake(s) for seed in service.SEEDS for s in service.cases(seed)]
        g = service.grouped(rows)
        self.assertEqual(len(g), 84)
        self.assertTrue(all(len(p) == 8 for p in g.values()))
        self.assertEqual(len(list(effects.sensitivity(g))), 336)
        self.assertEqual(len(list(transfers.per_arm(rows))), 48)
        both = list(service.fixed(rows))
        self.assertEqual(len(both), 56)
        self.assertTrue(all(r["both_on_target"] == 8 for r in both))
        self.assertTrue(
            all(
                r["pairs_saving_cpu_within_limits"] == 8
                for r in both
                if r["before"] == "T" and r["after"] == "U"
            )
        )
        maximum = [r for r in rows if not r["spec"]["qps"]]
        self.assertEqual(len(list(screen.evaluate(maximum, grouping=service.grouped))), 28)
        self.assertTrue(list(report.paired(rows, grouping=service.grouped)))
        # A missed target remains visible in the row and cannot be called a saving.
        slow = next(r for r in rows if r["spec"]["qps"] and r["spec"]["arm"] == "U")
        slow["load"]["elapsed_ns"] *= 2
        self.assertTrue(
            any(
                r["both_on_target"] == 7 and r["pairs_saving_cpu_within_limits"] == 7
                for r in service.fixed(rows)
            )
        )
        with self.assertRaises(ValueError):
            service.grouped(rows[1:])
        with self.assertRaises(ValueError):
            service.grouped(rows + [rows[0]])
        rows[0]["load"]["received"] -= 1
        with self.assertRaises(ValueError):
            service.grouped(rows)
