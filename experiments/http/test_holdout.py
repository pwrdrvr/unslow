"""Coverage for the width controls and the short oha diagnostic."""

import csv
from pathlib import Path
import unittest

import run
from wide import client, holdout

RESULTS = Path(__file__).parent / "wide/results"


class Holdout(unittest.TestCase):
    def test_opposite_winners_on_the_scoring_seed(self):
        rows = []
        for seed in (1, 2):
            for arm in "TSUH":
                # Reverse within both families between seeds.
                first = arm in ("T", "U")
                elapsed = 10000 if first == (seed == 1) else 20000
                rows.append(
                    [
                        dict(
                            spec=dict(arm=arm, seed=seed, block=i),
                            web=None,
                            catalog=None,
                            load=dict(
                                jobs=100,
                                elapsed_ns=elapsed,
                                p99_ns=10,
                                p999_ns=20,
                                costs=dict(user_us=10, sys_us=5, switches=0),
                            ),
                        )
                        for i in range(8)
                    ]
                )
        raw = [r for group in rows for r in group]

        def score(data):
            return list(holdout.score("layout", "echo", (1, 2), (("T", "S"), ("U", "H")), data))

        a, b = score(raw)
        self.assertEqual((a["stock"], a["unslow"], a["test"]), ("T", "U", 2))
        self.assertEqual((b["stock"], b["unslow"], b["test"]), ("S", "H", 1))
        self.assertEqual(a["stock_rps"], 5e6)
        self.assertEqual(score(raw[::-1]), [a, b])
        for damaged in (raw[:-1], raw + [raw[0]], raw[8:]):
            with self.assertRaises(ValueError):
                score(damaged)

    def test_short_oha_control_separate_from_timing(self):
        root = RESULTS / "intel-proxy"
        client.identities(root / "oha-identity.json")
        with (root / "oha-lanes.csv").open() as f:
            rows = list(csv.DictReader(f))
        plan = [
            (s["variant"], jobs)
            for jobs in (512, 2048, 32768)
            for s in client.cases(client.SEEDS[0], smoke=True)
            if s["case"] == "echo"
        ]
        for (arm, jobs), row in zip(plan, rows, strict=True):
            self.assertEqual((row.pop("variant"), row.pop("case")), (arm, "echo"))
            counts = {key: int(v) for key, v in row.items()}
            run.socket_counts(counts)
            self.assertEqual((counts["calls"], counts["jobs"]), (jobs, jobs))
            self.assertEqual((counts["lanes"], counts["errors"]), (128, 0))
            if jobs == 32768:
                self.assertEqual(counts["connections"], 128)
                self.assertGreaterEqual(counts["min_calls"], 150)
            if jobs == 512 and arm.startswith("U"):
                self.assertLess(counts["connections"], 128)
