"""Independent checks of 32-vCPU oha build identity, timing and socket coverage."""

import copy
import json
from pathlib import Path
import unittest

import report
from wide import client, effects


ROOT = Path(__file__).parent / "wide/results/intel-clients"


class ActualClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = client.read(ROOT)
        cls.programs = client.identities(ROOT / "identity.json")

    def test_separate_first_block_and_equal_sources(self):
        pilot = client.verify_preflight(ROOT, self.rows)
        self.assertEqual((len(pilot), len(self.rows)), (24, 384))
        self.assertEqual(sum(r["load"]["jobs"] for r in self.rows), 10551296)
        self.assertEqual(sum(r["web"]["connections"] for r in self.rows), 43008)
        self.assertGreater(min(r["web"]["min_calls"] for r in self.rows), 1)
        for path in [
            ROOT.parent / "intel-proxy/oha-identity.json",
            ROOT.parents[2] / "oha/results/identity.json",
        ]:
            original = json.loads(path.read_text())["original"]
            self.assertEqual(original, json.loads((ROOT / "identity.json").read_text())["original"])
        fake = [dict(self.rows[0], masks={}), *self.rows[1:]]
        with self.assertRaises(ValueError):
            client.verify_preflight(ROOT, fake)

    def test_both_clocks_and_cost_direction(self):
        r = self.rows[0]
        metrics = client.costs(r)
        load = r["load"]
        self.assertAlmostEqual(metrics["rate"], 1e9 * load["jobs"] / load["elapsed_ns"])
        self.assertAlmostEqual(metrics["process_rate"], 1e9 * load["jobs"] / load["process_ns"])
        self.assertAlmostEqual(
            metrics["client_cores"],
            1e3 * (load["costs"]["user_us"] + load["costs"]["sys_us"]) / load["process_ns"],
        )
        self.assertGreater(metrics["outside_ms"], 0)
        groups = client.groups(self.rows)
        self.assertEqual(len(list(effects.sensitivity(groups, measure=report.costs))), 192)
        for record in report.paired(self.rows, grouping=client.groups, measure=client.costs):
            if record["metric"] == "process_rate":
                key = tuple(record[k] for k in ("panel", "case", "before", "after"))
                self.assertEqual(
                    record["better"],
                    sum(a["load"]["process_ns"] > b["load"]["process_ns"] for a, b in groups[key]),
                )

    def test_bad_intervals_lane_counts_and_engine(self):
        for arm, name, value in (
            ("load", "process_ns", 1),
            ("web", "connections", 127),
            ("web", "connections", 129),
            ("binaries", "oha", "00" * 32),
        ):
            row = copy.deepcopy(self.rows[0])
            row[arm][name] = value
            with self.assertRaises(ValueError):
                client.validate(row, self.rows[0]["spec"], self.programs)
