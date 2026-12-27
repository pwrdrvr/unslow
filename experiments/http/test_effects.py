"""Exercise analysis and pairing using synthetic rows. No Linux host needed."""

import unittest

from wide import effects, plan, replay


def synthetic(s, ns=100, delta=10):
    n = 1000
    timing = ns + (delta if s["arm"] == "T" else 0)
    stats = {"user_us": timing, "sys_us": 0, "switches": 200}
    load = {
        "jobs": n,
        "ids": n * (n - 1) // 2,
        "warm": 16,
        "sent": 32,
        "received": 1,
        "elapsed_ns": n * timing,
        "p99_ns": timing,
        "p999_ns": timing,
        "costs": stats,
    }
    return dict(spec=s, web=stats, load=load, catalog=stats, masks=dict(server=[0]))


class Analysis(unittest.TestCase):
    def test_totals_and_launch_positions(self):
        for seed in plan.SEEDS:
            cases = plan.cases("server", seed)
            rows = list(map(synthetic, cases))
            groups = replay.grouped(rows)
            self.assertEqual(len(groups), 50)
            d = list(effects.sensitivity(groups))
            self.assertEqual(len(d), 200)
            for r in d:
                self.assertEqual(r["change_pct"], r["after_ran_first_pct"])
                self.assertEqual(r["change_pct"], r["after_ran_later_pct"])
                self.assertEqual(r["both_favor_after"], r["before"] == "T")
            base, after = groups["shared", "fork", "T", "U"][0]
            self.assertEqual(replay.measures(base)["total_cpu_ns"], 330)
            self.assertEqual(replay.measures(after)["total_cpu_ns"], 300)

    def test_omit_or_duplicate(self):
        rows = list(map(synthetic, plan.cases("traffic", plan.SEEDS[0])))
        with self.assertRaises(ValueError):
            replay.grouped(rows[1:])
        with self.assertRaises(ValueError):
            replay.grouped(rows + [rows[1]])
        with self.assertRaises(ValueError):
            list(effects.sensitivity({("shared", "fork", "T", "U"): [(rows[0], rows[1])]}))

    def test_basket_work_matched(self):
        rows = list(map(synthetic, plan.cases("server", plan.SEEDS[1])))
        self.assertEqual(len(effects.inline(rows)), 8)
        bad = next(row for row in rows if row["spec"]["case"] == "quote")
        bad["load"]["ids"] += 1
        with self.assertRaises(ValueError):
            effects.inline(rows)

    def test_scheduler_work_uses_raw_time(self):
        row = dict(
            spec=dict(stage="jobs"),
            measurement=dict(
                jobs="4",
                user_us="5",
                sys_us="3",
                wall_ns="4000",
                switches="8",
                p50_ns="1000",
                p99_ns="2000",
                p999_ns="3000",
                max_ns="4000",
            ),
        )
        costs = replay.measures(row)
        self.assertEqual(costs["rate"], 1e6)
        self.assertEqual(costs["total_cpu_ns"], 2000)
        self.assertEqual(costs["switches"], 2)
        self.assertEqual(costs["p999_us"], 3)
