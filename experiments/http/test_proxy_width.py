"""Reproduction and negative controls for per-client upstream reuse."""

from collections import Counter, defaultdict
from copy import deepcopy
from itertools import pairwise, permutations
from pathlib import Path
import unittest
from unittest.mock import patch

from proxy import trial
from wide import audit, proxy_width, upstream

ROOT = Path(__file__).resolve().parent / "wide/results/intel-followup"


class ProxyWidth(unittest.TestCase):
    def test_clean_subset(self):
        rows = upstream.read(ROOT / "upstream.jsonl.gz", upstream.cases())
        stats = list(proxy_width.persistence(upstream.grouped(rows)))
        exact = [r for r in stats if r["case"] == "128" and r["metric"] == "rate"]
        self.assertEqual([r["both"] for r in exact], [5, 7])
        self.assertEqual([r["passed"] for r in exact], [5, 7])
        proxy_width.replay(ROOT, True, True)
        r = next(x for x in rows if proxy_width.persistent(x))
        for section, key in (
            ("web", "timed_opens"),
            ("catalog", "max_calls"),
            ("web", "warm_opens"),
        ):
            bad = deepcopy(r)
            bad[section][key] += 1
            self.assertFalse(proxy_width.persistent(bad))
            with self.assertRaises(ValueError):
                upstream.validate(bad, bad["spec"])

    def test_server_socket_totals(self):
        rows = list(audit.followup(ROOT, ["width", "placement", "proxy", "upstream"]))
        audit.save(ROOT, rows, True, "followup-")
        direct = [r for r in rows if r["spec"]["stage"] != "proxy"]
        self.assertEqual(sum(r["web"]["connections"] for r in direct), 40960)
        self.assertEqual(min(r["web"]["min_calls"] for r in direct), 214)

    def test_width_cross_and_balance(self):
        rows = []
        groups = defaultdict(list)
        for s in proxy_width.cases():
            groups[s["seed"], s["policy"], s["block"]].append((s["width"], s["arm"]))
            rows.append(dict(spec=s))
        self.assertEqual((len(rows), len(groups)), (256, 32))
        self.assertEqual(len(list(proxy_width.cases(True))), 32)
        self.assertEqual(len(proxy_width.grouped(rows)), 52)
        with self.assertRaises(ValueError):
            proxy_width.grouped(rows[:-1])
        with self.assertRaises(ValueError):
            proxy_width.grouped(rows + [rows[-1]])
        for seed, policy in {(s, p) for s, p, _ in groups}:
            blocks = [groups[seed, policy, b] for b in range(8)]
            for col in zip(*blocks, strict=True):
                self.assertEqual(len(set(col)), 8)
            self.assertEqual(
                Counter(x for b in blocks for x in pairwise(b)), Counter(permutations(blocks[0], 2))
            )

    def test_construction_with_fewer_workers_than_cpus(self):
        class ObservedCommand(Exception):
            pass

        mask = list(range(32))
        with patch("proxy.trial.subprocess.Popen", side_effect=ObservedCommand) as process:
            with self.assertRaises(ObservedCommand):
                with trial.relay("bin", mask, True, 12345, "per-client", workers=8):
                    self.fail()
            cmd = process.call_args.args[0]
            self.assertEqual(cmd[2], ",".join(map(str, mask)))
            self.assertEqual(cmd[3:6], ["bin", "8", "true"])
            self.assertEqual(cmd[-1], "per-client")
            with self.assertRaises(ValueError):
                with trial.relay("bin", mask, True, 12345, workers=33):
                    self.fail()
