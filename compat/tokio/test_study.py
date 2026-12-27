"""Checks for the unchanged-application study. No Tokio checkout is needed."""
import unittest
from types import SimpleNamespace

import study


def metric(label, lo, hi, state):
    return study.record("probes", "ping", 4, label, 6, 100, 90, (lo + hi)/2,
                        lo, hi, 5, state)


class Decisions(unittest.TestCase):
    def test_do_not_call_tolerance_a_win(self):
        for lo, hi, state, direction in [
            (-12, -5, "WITHIN", "gain"), (-90, -4.9, "WITHIN", "within"),
            (-5, 5, "WITHIN", "inside"), (6, 12, "REGRESSION", "loss"),
            (-10, 5.1, "INCONCLUSIVE", "open"),
        ]:
            with self.subTest(low=lo, high=hi):
                self.assertEqual(metric("cpu_ns/op", lo, hi, state)["direction"], direction)

    def test_joint_gain_does_not_hide_a_tail_regression(self):
        times = [metric(label, -10, -8, "WITHIN") for label in ("wall_ns/op", "cpu_ns/op")]
        [cell] = study.grouped(times + [metric("p99_ns", 11, 13, "REGRESSION")])
        self.assertEqual(cell["cpu_and_wall_gain"], 1)
        self.assertEqual(cell["disposition"], "regression")
        self.assertEqual(cell["over_budget"], "p99_ns")
        [cell] = study.grouped(times[:1])
        self.assertEqual(cell["cpu_and_wall_gain"], "")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            list(study.grouped(times * 2))

    def test_probe_plan(self):
        matrix = SimpleNamespace(ROUNDS={"a": 1, "b": 2}, WORKERS=(1, 2, 4, 12))
        jobs = list(study.schedule(matrix, None, "probes", 6))
        self.assertEqual(len(jobs), 2 * 4 * 6 * 2)
        for a, b in zip(jobs[::2], jobs[1::2]):
            self.assertEqual(a[:3], b[:3])
            self.assertEqual({a[3], b[3]}, {"stock", "owner"})
            self.assertEqual((a[5], b[5]), (0, 1))
        for n in matrix.WORKERS:
            for case in matrix.ROUNDS:
                self.assertEqual(sum(r[1:4] == (n, case, "owner") and r[5] == 0 for r in jobs), 3)

    def test_criterion_accounting_and_missing_rep(self):
        matrix = SimpleNamespace(CRITERION=("a", "b"))
        gate = SimpleNamespace(metrics=lambda _: {})
        codes = {("criterion", k): k for k in ("stock", "owner")}
        data = [dict(source=study.REV, platform="linux", binary_sha256=arm, case=case,
                     rep=rep, variant="base" if arm == "stock" else "candidate",
                     position=pos, flavor=mode, quick=False, n=n, user=1, sys=2, wall=3,
                     vol=0, invol=0, host_ticks=11, steal_ticks=1)
                for rep, n, case, arm, mode, pos in study.schedule(matrix, None, "criterion", 2)]

        def checked(items):
            return study.verify(matrix, None, gate, codes, "criterion", 2, items)

        rows, processes = checked(data)
        self.assertEqual((len(rows), len(processes)), (8, 4))
        with self.assertRaises(ValueError):
            checked(data[:-4])
        for field, value in [("binary_sha256", "stale"), ("user", 44), ("quick", True),
                             ("platform", "darwin"), ("position", 1), ("steal_ticks", 12)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                altered = list(data)
                altered[1] = {**altered[1], field: value}
                checked(altered)

class Tables(unittest.TestCase):
    def test_upper_bound_and_regressions(self):
        import tables
        cols = {"cpu": metric("cpu_ns/op", -9, -6, "WITHIN"),
                "wall": metric("wall_ns/op", -8, -7, "WITHIN")}
        self.assertEqual(tables.verdict(cols), "Gain")
        cols["tail"] = metric("p99_ns", -3, 4, "WITHIN")
        self.assertEqual(tables.verdict(cols), "Within")
        self.assertEqual(tables.verdict({"tail": cols["tail"]}), "Inside")
        cols["late"] = metric("late", -4, 9, "INCONCLUSIVE")
        self.assertEqual(tables.verdict(cols), "Open")
        cols["other"] = metric("other", 7, 15, "REGRESSION")
        self.assertEqual(tables.verdict(cols), "Loss")
        for row in cols.values():
            tables.check(row)
        with self.assertRaises(ValueError):
            tables.check({**cols["cpu"], "high": 5.2})
        with self.assertRaises(ValueError):
            tables.check({**cols["late"], "pairs": 5})
        with self.assertRaises(ValueError):
            tables.check({**cols["other"], "direction": "inside"})
        with self.assertRaises(ValueError):
            tables.cells(list(cols.values()))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            tables.cells([cols["cpu"], cols["cpu"]])

    def test_two_http_arms_cannot_change_client(self):
        matrix = SimpleNamespace()
        service = SimpleNamespace(CASES=[("echo", 4000, 16)], WORKERS=[1],
                                  costs=lambda x: {})
        codes = {("http", a): a for a in ("stock", "owner")}
        rows = [dict(source=study.REV, platform="linux", binary_sha256=arm, case=case[0],
                     rep=rep, variant="base" if arm == "stock" else "candidate",
                     position=pos, flavor=mode, workers=n, user=1, sys=2, wall=3,
                     host_ticks=11, steal_ticks=0, vol=0, invol=0,
                     runtime=([[0]*7], 0, 0), smoke=False, rate=4000, lanes=16,
                     client_sha256="stock", driver_cpu_ns=1, p95_ns=2, p999=3, usage=[])
                for rep, n, case, arm, mode, pos in study.schedule(matrix, service, "http", 2)]

        def verify(items):
            return study.verify(matrix, service, None, codes, "http", 2, items)
        verify(rows)
        for name, value in [("client_sha256", "owner"), ("smoke", True), ("rate", 100),
                            ("runtime", ([], 0, 0)), ("user", float("inf"))]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                verify([{**rows[0], name: value}, *rows[1:]])
        with self.assertRaises(ValueError):
            verify(rows + rows[-1:])
