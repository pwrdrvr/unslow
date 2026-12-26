import unittest
from derive import attribution, bridge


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

    def test_decreasing_system_time(self):
        def row(u, s):
            return [dict(trial="1", user_us=str(u), sys_us=str(s))]
        a, b = row(10, 4), row(20, 2)
        self.assertEqual(attribution(a, b)["min_user_share_pct"], 125)
        self.assertEqual(attribution(b, a)["min_user_share_pct"], "")
        self.assertEqual(attribution(b, b)["max_user_share_pct"], "")


if __name__ == "__main__":
    unittest.main()
