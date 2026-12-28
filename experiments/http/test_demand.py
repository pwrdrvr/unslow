"""Regression checks for the alternative reading of the HTTP archive."""

import unittest

import demand
import verify


def point(cost, rate, p99=10):
    return dict(
        total_cpu_ns=cost,
        web_cpu_ns=cost / 2,
        load_cpu_ns=cost / 2,
        rate=rate,
        elapsed_ms=1e6 / rate,
        p50_us=1,
        p99_us=p99,
        p999_us=100,
    )


def replay(target, pairs):
    return [demand.by_order(dict(demand=target), i, pairs) for i in (1, 2)]


class Demand(unittest.TestCase):
    def test_loopback_affinity(self):
        row = dict(masks=dict(client=[2], server=[0]))
        self.assertEqual(verify.placement(row), "disjoint_logical")
        row["machine"] = dict(cores=[[0, 2], [1, 3]])
        self.assertEqual(verify.placement(row), "shared_core")
        row["masks"]["client"] = [3]
        self.assertEqual(verify.placement(row), "disjoint_cores")
        row["masks"]["client"] = [0, 3]
        self.assertEqual(verify.placement(row), "overlap")
        proxy = dict(pooled=False, client=[4, 5], origin=[6, 7], mask=[0, 4])
        self.assertEqual(verify.placement(proxy), "overlap")

    def test_more_rate_at_higher_cpu_is_reported_in_both_dimensions(self):
        rows = replay(0, [(point(100, 100), point(110, 130, 50))] * 8)
        self.assertIsNone(rows[0]["both_reached_98pct"])
        summary = demand.summarize([rows])
        self.assertEqual(summary["uncapped_rate_up_5pct"], 1)
        self.assertEqual(summary["uncapped_rate_and_cpu_up_5pct"], 1)
        self.assertEqual(summary["uncapped_faster_more_cpu_pairs"], 16)

    def test_lagging_arm_cannot_claim_paced_savings(self):
        pairs = [(point(100, 100), point(90, 98, 11))] * 8
        rows = replay(100, pairs)
        self.assertIsNone(rows[0]["expensive_faster"])
        self.assertEqual(demand.summarize([rows])["paced_cpu_down_5pct_but_p99_up_5pct"], 1)
        pairs[0] = (point(100, 100), point(90, 97))
        summary = demand.summarize([replay(100, pairs)])
        self.assertEqual(summary["paced_incomplete"], 1)
        self.assertEqual(summary["paced_pairs_reaching_98pct"], 14)
        self.assertEqual(summary["paced_cpu_down_5pct"], 0)

    def test_cpu_intensity_is_from_individual_processes(self):
        # The product of the cross-run medians would give 1.5625 instead.
        rows = replay(
            0,
            [
                (point(1_000_000, 1000), point(500_000, 2000)),
                (point(250_000, 4000), point(250_000, 4000)),
            ]
            * 4,
        )
        self.assertEqual(rows[0]["t_total_cpu_per_elapsed"], 1)
        self.assertEqual(rows[0]["u_total_cpu_per_elapsed"], 1)
        self.assertEqual(rows[0]["expensive_faster"], 0)

    def test_missing_blocks_and_opposite_orders(self):
        with self.assertRaises(ValueError):
            replay(0, [(point(100, 100), point(110, 110))] * 7)
        rows = replay(0, [(point(100, 100), point(90, 110))] * 8)
        rows[1] = replay(0, [(point(100, 100), point(90, 90))] * 8)[1]
        summary = demand.summarize([rows])
        self.assertEqual(summary["uncapped_rate_down_5pct"], 0)
        self.assertEqual(summary["uncapped_rate_up_5pct"], 0)

    def test_medians_can_improve_while_individual_pairs_are_slower(self):
        pairs = [(point(100, 100), point(100, 110))] * 7
        pairs.append((point(100, 100), point(100, 90)))
        rows = replay(0, pairs)
        self.assertEqual(rows[0]["rate_higher_in"], 7)
        self.assertEqual(rows[0]["longest_ms"], 1e6 / 90)
        summary = demand.summarize([rows])
        self.assertEqual(summary["uncapped_rate_up_5pct"], 1)
        self.assertEqual(summary["uncapped_rate_up_5pct_all_pairs_faster"], 0)
