from collections import Counter, defaultdict
from contextlib import ExitStack
import itertools
import unittest
from unittest.mock import patch

import run
from wide import client, long_echo, placement, width, plan, upstream, figure


class FurtherChecks(unittest.TestCase):
    def test_echo_chart_uses_original_units(self):
        rows = []
        for spec in width.cases():
            rows.append(
                dict(
                    spec=spec,
                    web=None,
                    catalog=None,
                    load=dict(
                        jobs=65536,
                        elapsed_ns=327680000,
                        p99_ns=1000000,
                        p999_ns=12000000,
                        costs=dict(user_us=65536, sys_us=65536 * 69, switches=1),
                    ),
                )
            )
        values = list(figure.ranges(rows))
        self.assertEqual(len(values), 32)
        self.assertEqual(
            {r["metric"]: r["first"] for r in values},
            dict(rate=200000, total_cpu_ns=70000, p99_us=1000, p999_us=12000),
        )
        self.assertIn("70.00 µs per reply", figure.svg(values))
        with self.assertRaises(ValueError):
            list(figure.ranges([r for r in rows if r["spec"]["block"] != 0]))

    def test_proxy_policy_schedule(self):
        rows = []
        for s in upstream.cases():
            rows.append(
                dict(
                    spec=s,
                    lanes=s["lanes"],
                    engine=s["arm"],
                    jobs=s["jobs"],
                    web=dict(warm_opens=s["lanes"], timed_opens=0, policy=s["policy"]),
                    catalog=dict(at_most_one_call=0),
                )
            )
        self.assertEqual(len(rows), 128)
        self.assertEqual(len(list(upstream.cases(True))), 16)
        self.assertEqual(len(upstream.grouped(rows)), 16)
        for pairs in upstream.grouped(rows).values():
            self.assertEqual(len(pairs), 8)
            self.assertEqual(
                sum(a["spec"]["position"] < b["spec"]["position"] for a, b in pairs), 4
            )
        self.assertEqual(sum(c["clean"] for c in upstream.counts(rows)), 128)
        rows[0]["web"]["timed_opens"] = 1
        self.assertEqual(sum(c["clean"] for c in upstream.counts(rows)), 127)
        with self.assertRaises(ValueError):
            upstream.grouped(rows + [rows[0]])

    def test_each_arm_is_first_and_last(self):
        for source in (width.cases, placement.cases, long_echo.cases):
            orders = defaultdict(lambda: defaultdict(list))
            for s in source():
                orders[s["panel"], s["seed"]][s["block"]].append(s["arm"])
            for groups in orders.values():
                self.assertEqual(len(groups), 8)
                names = set(groups[0])
                for col in zip(*groups.values(), strict=True):
                    self.assertEqual(set(col), names)
                    self.assertEqual(len(set(Counter(col).values())), 1)
                adjacent = Counter(
                    pair for row in groups.values() for pair in itertools.pairwise(row)
                )
                self.assertEqual(set(adjacent), set(itertools.permutations(names, 2)))
                self.assertEqual(len(set(adjacent.values())), 1)

    def test_stage_exact_counts(self):
        self.assertEqual(len(list(width.cases())), 192)
        self.assertEqual(len(list(placement.cases())), 128)
        self.assertEqual(len(list(long_echo.cases())), 32)
        for source in (width.cases, placement.cases):
            raw = [dict(spec=s) for s in source()]
            for pairs in width.grouped(raw).values():
                self.assertEqual(len(pairs), 8)
                for a, b in pairs:
                    x, y = a["spec"], b["spec"]
                    for k in (
                        "block",
                        "seed",
                        "panel",
                        "case",
                        "jobs",
                        "client",
                        "size",
                        "lanes",
                        "route",
                    ):
                        self.assertEqual(x[k], y[k])

    def test_pool_size_is_not_affinity(self):
        mask = list(range(32))
        with patch("run.subprocess.Popen") as popen, ExitStack() as stack:
            run.Endpoint(stack, "program", mask, "tokio", "serve", "echo", 65536, workers=4)
            command = popen.call_args.args[0]
            self.assertEqual(command[2], ",".join(map(str, mask)))
            self.assertEqual(command[3:7], ["program", "tokio", "4", "serve"])
            with self.assertRaises(ValueError):
                run.Endpoint(stack, "program", mask, "tokio", "serve", "echo", workers=33)
        for s in width.cases():
            masks = plan.masks([[i, i + 16] for i in range(16)], s["panel"])
            self.assertEqual(len(masks["server"]), max(width.WIDTHS[s["panel"]]))
            self.assertEqual(s["workers"], int(s["arm"][1:]))
            self.assertIn(s["workers"], width.WIDTHS[s["panel"]])

    def test_actual_client_plans(self):
        for seed in client.SEEDS:
            rows = [dict(spec=s) for s in client.cases(seed)]
            self.assertEqual(len(rows), 192)
            self.assertEqual(len(client.groups(rows)), 24)
            for pairs in client.groups(rows).values():
                self.assertEqual(
                    sum(a["spec"]["position"] < b["spec"]["position"] for a, b in pairs), 4
                )
            with self.assertRaises(ValueError):
                client.groups(rows + [rows[0]])

    def test_actual_client_smoke_keeps_full_requests_and_lane_counts(self):
        for seed in client.SEEDS:
            smoke = list(client.cases(seed, smoke=True))
            regular = [s for s in client.cases(seed) if s["block"] == 0]
            self.assertEqual(len(smoke), 24)
            self.assertEqual(smoke, [dict(s, smoke=True) for s in regular])
            for s in smoke:
                self.assertEqual(
                    (s["jobs"], s["lanes"]),
                    (1024, 32) if s["case"] == "large" else (32768, 128),
                )
