"""Independent checks against archived comparisons and the underlying connections."""

from collections import Counter
import csv
import gzip
import json
import unittest

import explore
import screen


def score_key(item, run):
    label = item["study"]
    panel = item["panel"] if label == "Initial" else str(run["seed"])
    case = item["case"]
    if label == "Proxy widths":
        case = item["key"]
    elif case == "proxy":
        case = str(item["lanes"])
    return (item["folder"], str(run["seed"]), panel, case, item["stock"], item["unslow"])


def scores():
    for f in sorted(explore.WIDE.glob("*/*screen.csv*")):
        opener = gzip.open if f.suffix == ".gz" else open
        with opener(f, "rt") as stream:
            for row in csv.DictReader(stream):
                a, b = row["before"], row["after"]
                if row["panel"] == "jobs32" or a[0] + b[0] not in ("TU", "SH") or a[1:] != b[1:]:
                    continue
                yield (
                    (f.parent.name, row.get("seed", row["panel"]), row["panel"], row["case"], a, b),
                    row,
                )


class OfflineStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = explore.compile_data()
        cls.items = cls.data["items"]

    def test_inventory_from_sources(self):
        # Count each process by its order and compare the aggregate workload.
        observed = Counter()
        for f in sorted(explore.WIDE.glob("*/*.jsonl.gz")):
            with gzip.open(f, "rt") as stream:
                for line in stream:
                    r = json.loads(line)
                    if "measurement" in r:
                        continue
                    s = r["spec"]
                    observed[f.parent.name, s["seed"], s["panel"], s["jobs"]] += 1
        actual = Counter()
        for item in self.items:
            for r in item["runs"]:
                actual[item["folder"], r["seed"], item["panel"], item["jobs"]] += sum(
                    len(pair) for pair in r["blocks"]
                )
        self.assertEqual(actual, observed)

    def test_every_scored_point(self):
        expected = dict(scores())
        for item in self.items:
            for r in item["runs"]:
                if item["demand"]:
                    self.assertEqual(r["result"], "paced")
                    self.assertIsNone(r["blockWins"])
                    self.assertIsNone(r["stable"])
                    continue
                key = score_key(item, r)
                target = expected.pop(key)
                self.assertEqual(r["result"], target["verdict"], key)
                self.assertEqual(r["blockWins"], int(target["wins"]), key)
                self.assertEqual(r["stable"], int(target["omitted_wins"]), key)
                for k, change in zip(screen.FIELDS, r["changes"], strict=True):
                    self.assertAlmostEqual(
                        change, 100 * (float(target[k + "_ratio"]) - 1), delta=0.000056
                    )
        self.assertFalse(expected)

    def test_keepalive_and_cpu(self):
        data = self.data
        for item in self.items:
            for r in item["runs"]:
                for pair in r["blocks"]:
                    for trace in pair:
                        row = dict(zip(data["fields"], trace, strict=True))
                        self.assertAlmostEqual(
                            row["total_cpu_ns"], row["user_ns"] + row["sys_ns"], delta=0.00001
                        )
                        for field in ("user_ns", "sys_ns", "switches"):
                            pieces = [row[k + "_" + field] for k in ("web", "load", "catalog")]
                            self.assertAlmostEqual(
                                row[field], sum(v for v in pieces if v is not None), delta=2.1e-6
                            )
                        for part in ("web", "load", "catalog"):
                            if row[part + "_cpu_ns"] is not None:
                                self.assertAlmostEqual(
                                    row[part + "_cpu_ns"],
                                    row[part + "_user_ns"] + row[part + "_sys_ns"],
                                    delta=1.6e-6,
                                )
                        if item["endpoint"] != "proxy":
                            self.assertEqual(item["lanes"], row["accepted"])
                            if row["one"] is not None:
                                self.assertEqual(row["one"], 0)
                        if row["min_calls"] is not None:
                            count = item["jobs"] + item["warm"]
                            self.assertLessEqual(row["min_calls"] * row["accepted"], count)
                            self.assertGreaterEqual(row["max_calls"] * row["accepted"], count)

    def test_echo_positions_and_actual_oha(self):
        echoes = actual = 0
        for item in self.items:
            if item["study"] == "Long echo":
                for r in item["runs"]:
                    self.assertEqual(r["directions"], 8)
                    echoes += 8
            if item["study"] == "Client builds" and item["route"] in ("upload", "download", "echo"):
                self.assertEqual(item["endpoint"], "client")
                for r in item["runs"]:
                    for cpu, rate, _, _ in r["blockChanges"]:
                        self.assertGreater(cpu, 0)
                        self.assertGreater(rate, 0)
                        actual += 1
        self.assertEqual((echoes, actual), (48, 96))

    def test_ordered_basket(self):
        (match,) = [
            i
            for i in self.items
            if i["study"] == "Server widths" and i["route"] == "fork" and i["workers"] == 16
        ]
        self.assertEqual([r["blockWins"] for r in match["runs"]], [8, 8])
        self.assertEqual([round(r["med"][0][1]) for r in match["runs"]], [263682, 266709])

    def test_transfer_cost_components(self):
        fields = self.data["fields"]
        web, client = fields.index("web_sys_ns"), fields.index("load_cpu_ns")
        switches, cpu = fields.index("web_switches"), fields.index("total_cpu_ns")
        counts = Counter()
        for x in self.items:
            if x["study"] not in ("Long echo", "8 GiB streams") or x["workers"] != 32:
                continue
            for order in x["runs"]:
                for stock, owner in order["blocks"]:
                    counts[x["study"], x["route"]] += 1
                    self.assertGreater(owner[switches], stock[switches])
                    if x["route"] == "download":
                        self.assertGreater(owner[web], stock[web])
                        self.assertGreater(owner[cpu], stock[cpu])
                    else:
                        self.assertLess(owner[web], stock[web])
                        self.assertLess(owner[cpu], stock[cpu])
                    if x["route"] == "upload":
                        self.assertGreater(owner[client], stock[client])
                        self.assertGreater(stock[web] - owner[web], stock[cpu] - owner[cpu])
        self.assertEqual(
            counts,
            {
                ("Long echo", "echo"): 48,
                ("8 GiB streams", "echo"): 32,
                ("8 GiB streams", "upload"): 32,
                ("8 GiB streams", "download"): 32,
            },
        )

    def test_embedded_data(self):
        body = explore.render(self.data)
        payload = body.split(b'<script id="observations" type="application/json">')[1].split(
            b"</script>"
        )[0]
        self.assertEqual(json.loads(payload), self.data)
        self.assertNotIn(b"__RESULTS__", body)

    def test_control_options(self):
        from wide import alternatives

        rows = {
            (*tuple(r[k] for k in explore.SAME_WORK), r["candidate"], r["seed"]): r
            for info, pool in alternatives.groups()
            for r in alternatives.evaluate(info, pool)
            if r["runtime"] == "unslow"
        }
        for x in self.items:
            if "options" not in x:
                continue
            self.assertFalse(x["demand"])
            for i, run in enumerate(x["runs"]):
                ref = rows.pop((*tuple(x[k] for k in explore.SAME_WORK), x["unslow"], run["seed"]))
                choices = {o["stock"]: o["scores"][i] for o in x["options"]}
                self.assertCountEqual(choices, ref["alternatives"].split())
                self.assertEqual(
                    choices[x["stock"]], dict(result=run["result"], changes=run["changes"])
                )
                for idx, k in enumerate(screen.FIELDS):
                    self.assertEqual(choices[ref[k + "_against"]]["changes"][idx], ref[k + "_pct"])
                self.assertEqual(
                    all(o["result"] == "win" for o in choices.values()), ref["result"] == "win"
                )
        self.assertFalse(rows)

    def test_disjoint_repeats(self):
        from wide import replication

        rows = list(replication.summarize(self.items))
        self.assertEqual(
            Counter(r["classification"] for r in rows),
            {"all loss": 12, "all win": 2, "other": 41, "paced": 2},
        )
        winners = [r for r in rows if r["classification"] == "all win"]
        self.assertCountEqual(
            [(r["panel"], r["route"], r["layout"], r["pair_passes"]) for r in winners],
            [("shared", "upload", "pool", 44), ("shared", "echo", "pool", 44)],
        )
        (long,) = [r for r in rows if r["study"] == "Long echo"]
        self.assertEqual(
            (long["cpu_rate_p99_pairs"], long["pair_passes"], long["passes"]), (48, 34, 5)
        )
        with self.assertRaises(ValueError):
            list(replication.summarize([self.items[0]]))
        with self.assertRaises(ValueError):
            list(replication.summarize([self.items[0], self.items[0]]))
