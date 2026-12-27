from copy import deepcopy
from statistics import median
import unittest

import report
import screen
from wide import alternatives as alt


def samples(cpu, rate, tail, extreme):
    return [dict(total_cpu_ns=cpu, rate=rate, p99_us=tail, p999_us=extreme)] * 8


class Alternatives(unittest.TestCase):
    def test_strongest_competitor_varies_per_metric(self):
        refs = {
            "A": samples(90, 85, 140, 90),
            "B": samples(120, 100, 105, 110),
            "C": samples(110, 80, 100, 100),
        }
        r = alt.score(samples(85, 106, 101, 99), refs)
        self.assertEqual([r[k + "_against"] for k in screen.FIELDS], ["A", "B", "C", "A"])
        self.assertEqual(r["result"], "win")
        self.assertEqual(r["lower_cpu_faster"], 1)
        self.assertEqual(alt.score(samples(85, 106, 101, 100), refs)["result"], "loss")
        self.assertEqual(alt.score(samples(85, 100, 101, 99), refs)["lower_cpu_faster"], 0)

    def test_compare_ratios_of_medians(self):
        candidate = samples(20, 100, 10, 10)
        baseline = samples(100, 98, 11, 12)[:4] + samples(10, 98, 11, 12)[:4]
        x = alt.score(candidate, dict(D=baseline, C=baseline))
        self.assertAlmostEqual(x["total_cpu_ns_pct"], 100 * (20 / 55 - 1), places=4)
        self.assertEqual(x["total_cpu_ns_against"], "C")
        self.assertEqual(x["result"], "other")

    def test_require_same_work_and_complete_orders(self):
        meta, pool = next(alt.groups())
        for field in ("seed", "jobs", "size", "block"):
            changed = deepcopy(pool)
            next(iter(changed.values()))[2][1]["spec"][field] = -1
            with self.assertRaises(ValueError):
                alt.align(changed)
        changed = deepcopy(pool)
        next(iter(changed.values())).pop()
        with self.assertRaises(ValueError):
            alt.align(changed)
        rows = list(alt.evaluate(meta, pool))
        with self.assertRaises(ValueError):
            alt.summarize(rows)
        with self.assertRaises(ValueError):
            alt.summarize(rows + rows)

    def test_every_reported_comparison_independently(self):
        rows = []
        for meta, pool in alt.groups():
            by_label = {}
            for side in (0, 1):
                for names, pairs in pool.items():
                    by_label[names[side]] = {
                        k: median(report.costs(pair[side])[k] for pair in pairs)
                        for k in screen.FIELDS
                    }
            for r in alt.evaluate(meta, pool):
                rows.append(r)
                ratios = []
                for label in r["alternatives"].split():
                    vals = [by_label[r["candidate"]][f] / by_label[label][f] for f in screen.FIELDS]
                    ratios.append(vals)
                    if label == r["matched"]:
                        self.assertEqual(r["matched_result"], screen.verdict(vals))
                self.assertEqual(
                    r["result"] == "win", all(screen.verdict(s) == "win" for s in ratios)
                )
                self.assertEqual(
                    r["result"] == "loss", any(screen.verdict(s) == "loss" for s in ratios)
                )
                self.assertEqual(r["lower_cpu_faster"], all(x[0] < 1 < x[1] for x in ratios))
        counts = alt.summarize(rows)
        self.assertEqual(counts["unslow"]["tested"], counts["tokio"]["tested"])
        self.assertEqual(len(rows), 4 * counts["unslow"]["tested"])
