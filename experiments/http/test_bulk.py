from collections import Counter, defaultdict
from itertools import pairwise, permutations
import unittest
import run
from wide import bulk, plan


class LongTransfers(unittest.TestCase):
    def test_full_order(self):
        grids = []
        masks = set()
        for seed in bulk.SEEDS:
            slots = defaultdict(lambda: defaultdict(list))
            rows = list(bulk.cases(seed))
            self.assertEqual(len(rows), 192)
            grids.append([(r["case"], r["arm"]) for r in rows])
            for s in rows:
                self.assertEqual(s["workers"], int(s["arm"][1:]))
                self.assertEqual(s["server"], plan.ENGINES[s["arm"][0]])
                self.assertEqual(s["qps"], 0)
                self.assertEqual(s["jobs"] * s["size"], 8 * (1 << 30))
                self.assertEqual((s["lanes"], s["jobs"]), (128, 131072))
                self.assertIn(
                    (s["client"], s["stage"], s["panel"]),
                    [("oha", "traffic", "oha32"), ("tokio", "server", "shared")],
                )
                m = plan.masks([[i, i + 16] for i in range(16)], s["panel"])
                masks.add(tuple((k, tuple(v)) for k, v in m.items()))
                self.assertEqual((len(m["server"]), len(m["client"])), (32, 12))
                series = slots[s["route"]][s["block"]]
                self.assertEqual(len(series), s["position"])
                series.append((s["case"].split("-")[0], s["arm"]))
            self.assertEqual(set(slots), {"echo", "download", "upload"})
            for blocks in slots.values():
                self.assertEqual(
                    Counter(a for block in blocks.values() for a in pairwise(block)),
                    Counter(permutations(bulk.ARMS, 2)),
                )
                for pos in zip(*blocks.values(), strict=True):
                    self.assertCountEqual(pos, bulk.ARMS)
        self.assertEqual(len(masks), 1)
        self.assertNotEqual(*grids)

    def test_comparisons(self):
        rows = [dict(spec=s) for seed in bulk.SEEDS for s in bulk.cases(seed)]
        for (seed, case, a, b), pairs in bulk.grouped(rows).items():
            self.assertEqual(len(pairs), 8)
            self.assertEqual(
                sum(right["spec"]["position"] > left["spec"]["position"] for left, right in pairs),
                4,
            )
            for left, right in pairs:
                s, t = left["spec"], right["spec"]
                self.assertEqual((s["arm"], t["arm"]), (a, b))
                self.assertEqual(s["case"], case)
                self.assertEqual(s["seed"], int(seed))
                for key in (
                    "jobs",
                    "block",
                    "route",
                    "lanes",
                    "client",
                    "stage",
                    "seed",
                    "panel",
                    "case",
                ):
                    self.assertEqual(s[key], t[key])
                sent, received = run.expected(
                    s["route"], s["size"], s["jobs"], s["lanes"], s["client"] == "oha"
                )
                self.assertEqual(max(sent, received), 8 * (1 << 30))
        self.assertEqual(len(bulk.grouped(rows)), 60)
        for broken in (rows[:-1], rows + [rows[0]]):
            with self.assertRaises(ValueError):
                bulk.grouped(broken)
