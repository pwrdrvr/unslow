import itertools
import unittest
import experiment as e


def row(key):
    sample = dict(**key, jobs=256, waves=64, steps=e.STEPS, digest=1, hold_ns=5_000_000,
                  wall_ns=70_000_000, user_us=30_000, sys_us=1_000, switches=42,
                  overtook=0, sent_before=6, due_before=7)
    for name, count in dict(marked=1, ordinary=255, followers=8, peers=24,
                            release=256, receiver=256, dispatch=256).items():
        ns = 5_100_000 if name == "marked" else 50_000
        sample[name] = dict(count=count, over_1ms=int(name == "marked"), total_ns=ns*count,
                            p50_ns=ns, p95_ns=ns, p99_ns=ns, p999_ns=ns, max_ns=ns)
    return sample


class Arrivals(unittest.TestCase):
    def setUp(self):
        self.key = dict(engine="tokio", path="ordered", block=0, position=3, load=25, period_ns=800_000)

    def test_every_setup_precedes_and_follows_every_other_setup(self):
        plan = list(e.schedule(8, 128_000))
        self.assertEqual(len(plan), 320)
        expected = set(itertools.product(e.LOADS, e.ARMS, e.PATHS))
        for a in range(0, 8, 2):
            order = [[(j["load"], j["engine"], j["path"]) for j in plan if j["block"] == b]
                     for b in [a, a+1]]
            self.assertEqual(set(order[0]), expected)
            self.assertEqual(order[0], order[1][::-1])
        for j in plan:
            self.assertEqual(j["period_ns"] * j["load"], 12_800_000)

    def test_changed_cost_work_or_arrival(self):
        e.validate(row(self.key), self.key, 64, 1)
        for k in ["jobs", "period_ns", "hold_ns", "steps", "digest", "wall_ns"]:
            changed = row(self.key)
            changed[k] = 0
            with self.assertRaises(ValueError):
                e.validate(changed, self.key, 64, 1)

    def test_no_credit_for_impossible_overtake(self):
        for path, amount in [("ordered", 1), ("independent", 7)]:
            key = dict(self.key, path=path)
            changed = row(key)
            changed["overtook"] = amount
            with self.assertRaises(ValueError):
                e.validate(changed, key, 64, 1)

    def test_missing_late_or_peer_jobs(self):
        for label in ("ordinary", "peers", "followers", "release"):
            changed = row(self.key)
            changed[label]["count"] -= 1
            with self.assertRaises(ValueError):
                e.validate(changed, self.key, 64, 1)

    def test_report_never_combines_rates(self):
        data = [row(k) for k in e.schedule(8, 200_000)]
        for r in data:
            if r["load"] == 80:
                r["user_us"] *= 2
        results = list(e.report(dict(smoke=False, blocks=8), data))
        self.assertEqual(len(results), 82)
        for r in results:
            self.assertEqual(r["cpu_delta"], 0)
            self.assertEqual(r["followers"], 64)


if __name__ == "__main__":
    unittest.main()
