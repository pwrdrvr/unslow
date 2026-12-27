from collections import Counter, defaultdict
from contextlib import redirect_stdout
import csv
import gzip
import io
from itertools import pairwise, permutations
import json
from pathlib import Path
import tempfile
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

    def test_replay_with_both_clocks(self):
        machine = dict(cores=[[i] for i in range(32)], arch="x86_64")
        stats = dict(user_us=20, sys_us=10, switches=3, voluntary=1, involuntary=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            for seed in bulk.SEEDS:
                with gzip.open(path / f"bulk-{seed}.jsonl.gz", "wt") as f:
                    for s in bulk.cases(seed):
                        outside = s["client"] == "oha"
                        n = s["jobs"]
                        warm = 0 if outside else 8 * s["lanes"]
                        sent, received = run.expected(s["route"], s["size"], n, s["lanes"], outside)
                        count = (n + warm) // s["lanes"]
                        web = dict(
                            stats,
                            calls=n + warm,
                            connections=s["lanes"],
                            at_most_one_call=0,
                            min_calls=count,
                            max_calls=count,
                        )
                        load = dict(
                            costs=stats,
                            jobs=n,
                            warm=warm,
                            elapsed_ns=1000000,
                            p50_ns=1,
                            p99_ns=5,
                            p999_ns=7,
                            max_ns=8,
                            received=received,
                        )
                        programs = dict(application="b" * 64)
                        if outside:
                            load.update(status=200, errors=0, process_ns=2000000)
                            programs["oha"] = plan.OHA["x86_64"]
                        else:
                            load.update(ids=n * (n - 1) // 2, sent=sent)
                        row = dict(
                            spec=s,
                            load=load,
                            web=web,
                            catalog=None,
                            machine=machine,
                            masks=plan.masks(machine["cores"], s["panel"]),
                            binaries=programs,
                            ticks=10,
                            steal=0,
                        )
                        print(json.dumps(row), file=f)
            with redirect_stdout(io.StringIO()):
                bulk.output(path, False)
                bulk.output(path, True)
            with gzip.open(path / "bulk-medians.csv.gz", "rt") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 48)
            for r in rows:
                self.assertEqual(r["process_rate"] == "", r["case"].startswith("hyper-"))
            with self.assertRaises(ValueError):
                partial = bulk.read(path)
                next(r["load"] for r in partial if r["spec"]["client"] == "oha").pop("process_ns")
                list(bulk.transfers.per_arm(partial))
