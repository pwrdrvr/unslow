import copy
import gzip
import io
import itertools
import json
import unittest
from contextlib import redirect_stdout

import keepalive
import run
from proxy import long, reuse, trial


class SocketAudit(unittest.TestCase):
    def test_complete_record(self):
        keepalive.audit(True)
        root = keepalive.ROOT / "proxy/connections"
        with redirect_stdout(io.StringIO()):
            reuse.verify(root, True)
            long.verify(root, True)

    def test_long_per_client_record(self):
        root = keepalive.ROOT / "proxy/connections"
        clean = []
        for seed in long.SEEDS:
            with gzip.open(root / f"{seed}.jsonl.gz", "rt") as f:
                for line in f:
                    row = json.loads(line)
                    if row["spec"]["policy"] == "per-client":
                        clean.append(row)
        self.assertEqual(len(clean), 32)
        for row in clean:
            self.assertEqual((row["web"]["warm_opens"], row["web"]["timed_opens"]), (20, 0))
            self.assertEqual(
                (row["catalog"]["min_calls"], row["catalog"]["max_calls"]), (4008, 4008)
            )
        bad = copy.deepcopy(clean[0])
        bad["catalog"].update(min_calls=4007, max_calls=4009)
        with self.assertRaises(ValueError):
            long.validate(bad, bad["spec"])

    def test_socket_summary_matches_exhaustive_small_counts(self):
        for n in range(1, 6):
            seen = {
                (min(ns), max(ns), sum(x <= 1 for x in ns), sum(ns))
                for ns in itertools.combinations_with_replacement(range(5), n)
            }
            for low, high, one, calls in itertools.product(
                range(5), range(5), range(n + 1), range(n * 4 + 1)
            ):
                key = (low, high, one, calls)
                try:
                    run.socket_counts(
                        dict(
                            min_calls=low,
                            max_calls=high,
                            at_most_one_call=one,
                            calls=calls,
                            connections=n,
                        )
                    )
                    valid = True
                except ValueError:
                    valid = False
                self.assertEqual(valid, key in seen, (n, key))

    def test_warm_and_timed_opens(self):
        root = keepalive.ROOT / "proxy/connections"
        data = reuse.read(root)
        self.assertEqual(len(data), 256)
        fixed = [r for r in data if r["pooled"] and r["web"]["policy"] == "per-client"]
        self.assertEqual(len(fixed), 64)
        for r in fixed:
            self.assertEqual((r["web"]["warm_opens"], r["web"]["timed_opens"]), (20, 0))
        for field in ("warm_opens", "timed_opens"):
            bad = copy.deepcopy(fixed[0])
            bad["web"][field] += 1
            with self.assertRaises(ValueError):
                trial.validate(bad)
        self.assertTrue(any(r["web"]["timed_opens"] > 0 for r in data))

    def test_per_socket_bounds(self):
        good = {
            "min_calls": 4,
            "max_calls": 6,
            "at_most_one_call": 0,
            "connections": 3,
            "calls": 15,
        }
        run.socket_counts(good)
        for k, bad in (("calls", 12), ("calls", 18), ("min_calls", 10), ("at_most_one_call", 1)):
            with self.assertRaises(ValueError):
                run.socket_counts(dict(good, **{k: bad}))
        with self.assertRaises(ValueError):
            run.socket_counts({"min_calls": 3})
        run.socket_counts(dict(good, min_calls=1, calls=13, at_most_one_call=1))
