"""Check the connection counts and compare joint directions against saved trials."""

import copy
import unittest
from pathlib import Path

from wide import audit

HERE = Path(__file__).resolve().parent / "wide/results"


class Audit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.amd = list(audit.primary(HERE / "amd", True))

    def test_all_primary_groups(self):
        for name, proxy in (("intel", False), ("amd", True)):
            root = HERE / name
            data = self.amd if proxy else list(audit.primary(root, proxy))
            audit.save(root, data, True)
            direct = [r for r in audit.sockets(data) if r["policy"] == "direct"]
            self.assertEqual(sum(r["trials"] for r in direct), 1568)
            self.assertEqual(sum(r["accepted"] for r in direct), 182272)
            for group in direct:
                self.assertEqual(group["accepted"], group["client_lanes"])

    def test_count_both_proxy_legs(self):
        rows = [r for r in self.amd if r["spec"]["stage"] == "proxy"]
        groups = list(audit.sockets(rows))
        self.assertEqual(sum(a["accepted"] for a in groups), 33403)
        self.assertEqual(sum(a["client_lanes"] for a in groups), 12032)
        self.assertTrue(all(a["timed_origin_opens"] == "" for a in groups))

    def test_unexpected_socket_and_trace_mismatch(self):
        original = self.amd[0]
        self.assertNotEqual(original["spec"]["stage"], "proxy")
        for name in ("calls", "connections"):
            first = copy.deepcopy(original)
            first["web"][name] += 1
            with self.assertRaises(ValueError):
                list(audit.sockets([first]))
        for name in ("machine", "binaries"):
            first = copy.deepcopy(original)
            if name == "machine":
                first[name]["arch"] = "unknown"
            else:
                first[name]["application"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "changed"):
                audit.save(HERE / "amd", [original, first], True)

    def test_joint_improvements(self):
        summaries = list(audit.directions(self.amd))
        longer = [r for r in summaries if r["panel"] == "long"]
        self.assertEqual(sum(r["cpu_rate_p99"] for r in longer), 16)
        self.assertEqual(sum(r["all_four"] for r in longer), 13)
        self.assertEqual(sum(r["pass_limits"] for r in longer), 10)
        for r in summaries:
            if r["panel"] == "pace32":
                self.assertEqual(r["pass_limits"], "")
            else:
                self.assertLessEqual(r["all_four"], min(r["cpu_rate_p99"], r["p999_down"]))
