"""The long transfer experiments keep both cores and useful work fixed within an order."""

from collections import Counter, defaultdict
from itertools import pairwise, permutations
import unittest

from wide import plan, transfers
import report
import screen


class Transfers(unittest.TestCase):
    def test_exact_counts_affinity_and_order(self):
        combined = []
        for seed in transfers.SEEDS:
            by_case = defaultdict(lambda: defaultdict(list))
            rows = list(transfers.cases(seed))
            self.assertEqual(len(rows), 192)
            combined.append([s["arm"] for s in rows])
            for s in rows:
                self.assertEqual(s["workers"], int(s["arm"][1:]))
                self.assertEqual(s["server"], plan.ENGINES[s["arm"][0]])
                self.assertEqual(s["size"], 65536)
                self.assertEqual(s["lanes"], 128)
                self.assertEqual(s["jobs"], 32768 if s["case"] == "paced" else 131072)
                self.assertEqual(s["qps"], 25000 if s["case"] == "paced" else 0)
                self.assertEqual(s["route"], "echo" if s["case"] == "echo" else "upload")
                for groups in ([[i] for i in range(32)], [[i, i + 16] for i in range(16)]):
                    masks = plan.masks(groups, s["panel"])
                    self.assertEqual(set(masks["server"]), set(range(32)))
                    self.assertEqual(len(masks["client"]), 12)
                    self.assertEqual(plan.layout(groups)["shared"], masks)
                block = by_case[s["case"]][s["block"]]
                self.assertEqual(len(block), s["position"])
                block.append(s["arm"])
            self.assertEqual(set(by_case), {"echo", "upload", "paced"})
            for blocks in by_case.values():
                self.assertEqual(len(blocks), 8)
                for column in zip(*blocks.values(), strict=True):
                    self.assertCountEqual(column, transfers.ARMS)
                self.assertEqual(
                    Counter(p for b in blocks.values() for p in pairwise(b)),
                    Counter(permutations(transfers.ARMS, 2)),
                )
        self.assertNotEqual(*combined)

    def test_analysis_keys_and_validation(self):
        rows = []
        for seed in transfers.SEEDS:
            for s in transfers.cases(seed):
                n = s["workers"]
                costs = dict(user_us=n, sys_us=0, switches=0)
                rows.append(
                    dict(
                        spec=s,
                        steal=0,
                        web=costs,
                        catalog=None,
                        load=dict(
                            jobs=s["jobs"],
                            elapsed_ns=5000 // n,
                            process_ns=6000 // n,
                            p99_ns=15,
                            p999_ns=20,
                            costs=costs,
                        ),
                    )
                )
        groups = transfers.grouped(rows)
        self.assertEqual(len(groups), 24)
        for (_, name, t, u), pairs in groups.items():
            self.assertEqual((len(pairs), t[1:]), (8, u[1:]))
            self.assertEqual(
                sum(x["spec"]["position"] > y["spec"]["position"] for x, y in pairs), 4
            )
            for x, y in pairs:
                for key in (
                    "route",
                    "seed",
                    "size",
                    "lanes",
                    "jobs",
                    "qps",
                    "workers",
                    "client",
                    "block",
                ):
                    self.assertEqual(x["spec"][key], y["spec"][key])
        self.assertTrue(list(report.paired(rows, grouping=transfers.grouped)))
        rated = [r for r in rows if not r["spec"]["qps"]]
        self.assertEqual(len(list(screen.evaluate(rated, grouping=transfers.grouped))), 16)
        self.assertEqual(len(list(transfers.per_arm(rows))), 48)
        held = list(transfers.selected(rows))
        self.assertEqual(len(held), 4)
        self.assertEqual(
            {(r["case"], r["stock"], r["unslow"]) for r in held},
            {("echo", "T32", "U32"), ("upload", "T32", "U32")},
        )
        with self.assertRaises(ValueError):
            transfers.grouped(rows[1:])
        with self.assertRaises(ValueError):
            transfers.grouped(rows + [rows[0]])
