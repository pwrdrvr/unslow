import unittest
from derive import attribution, bridge, step


def job(cpu, wall, system=0):
    return dict(jobs=1, cpu=cpu, user=cpu-system, system=system, wall=wall, p99=wall, p999=wall)


class Scaling(unittest.TestCase):
    def test_fully_occupied_can_be_slow(self):
        parts = bridge(job(100, 100), job(400, 100), 4)
        self.assertEqual(parts["user_gap"], 75)
        self.assertEqual(parts["unused_gap"], 0)
        self.assertEqual(parts["cpu_ratio"], 4)
        self.assertEqual(parts["speedup"], 1)

    def test_serial_dependency(self):
        parts = bridge(job(100, 100), job(100, 100), 4)
        self.assertEqual(parts["unused_gap"], 75)
        self.assertEqual(parts["cpu_ratio"], 1)
        self.assertEqual(parts["user_gap"], 0)

    def test_opposing_costs_and_base_idle_time(self):
        parts = bridge(job(80, 100, 20), job(120, 60, 10), 2)
        self.assertEqual(parts["elapsed_gap"], 10)
        self.assertEqual(parts["user_gap"], 25)
        self.assertEqual(parts["system_gap"], -5)
        self.assertEqual(parts["unused_gap"], -10)

    def test_step_uses_sums_and_drops_the_same_order(self):
        def row(i, wall):
            return dict(trial=i, jobs=7, checksum='42', wall_ns=wall,
                        user_us=5, sys_us=2, p99_ns=wall)
        groups = {("a", "x", n): [row(i, wall) for i, wall in enumerate(times)]
                  for n, times in [(4, [500]*5+[1500]), (8, [250]*5+[1500])]}
        change = step(groups, 'a', 'x')
        self.assertAlmostEqual(change['speedup'], 4000/2750, places=6)
        self.assertEqual(change['speedup_omit_min'], 1.4)
        self.assertEqual(change['speedup_omit_max'], 2)
        self.assertEqual(change['p99_ratio'], .5)
        self.assertEqual(change['cpu_ratio'], 1)

    def test_step_requires_the_same_work_and_orders(self):
        base = [dict(trial=i, jobs=1, checksum='42', wall_ns=2000, user_us=1, sys_us=0,
                     p99_ns=200) for i in range(6)]
        for change in (dict(jobs=2), dict(checksum='wrong'), dict(trial=2), dict(trial=7)):
            groups = {('a', 'x', 4): base, ('a', 'x', 8): [base[0] | change, *base[1:]]}
            with self.subTest(change=change), self.assertRaises(ValueError):
                step(groups, 'a', 'x')

    def test_decreasing_system_time(self):
        def row(u, s):
            return [dict(trial="1", user_us=str(u), sys_us=str(s))]
        a, b = row(10, 4), row(20, 2)
        self.assertEqual(attribution(a, b)["min_user_share_pct"], 125)
        self.assertEqual(attribution(b, a)["min_user_share_pct"], "")
        self.assertEqual(attribution(b, b)["max_user_share_pct"], "")


if __name__ == "__main__":
    unittest.main()
