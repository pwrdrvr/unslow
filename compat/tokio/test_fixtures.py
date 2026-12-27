"""Reject a missing macro case or an incomplete SSE run in the public record."""
import hashlib
import json
from pathlib import Path
import unittest

import fixtures


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((Path(__file__).parent / "results/fixtures.json").read_text())

    def test_complete(self):
        fixtures.verify(self.data)
        self.assertEqual(sum(r["checked"] for r in self.data["trials"]), 393_216)
        for name in fixtures.ARMS:
            full = list(self.data[name]["macro_checks"].values())
            self.assertEqual((full.count("ok"), full.count("mismatch")), (10, 2))
        core = "tests/fail/macros_core_no_default.rs"
        self.assertEqual(self.data["stock"]["narrow_checks"][core], "ok")
        self.assertEqual(self.data["owner"]["narrow_checks"][core], "error")

    def test_lost_case_or_duplicate_server(self):
        stock = self.data["stock"]
        saved = stock["server"]
        stock["server"] = self.data["owner"]["server"]
        with self.assertRaisesRegex(ValueError, "duplicate server"):
            fixtures.verify(self.data)
        stock["server"] = saved
        for key in fixtures.ARMS:
            self.data[key]["macro_checks"].pop("tests/pass/impl_trait.rs")
        with self.assertRaisesRegex(ValueError, "macro cases"):
            fixtures.verify(self.data)

    def test_wrong_trial_or_total(self):
        trial = self.data["trials"][-1]
        trial["arm"] = "stock"
        with self.assertRaisesRegex(ValueError, "unexpected trial"):
            fixtures.verify(self.data)
        trial["arm"] = "owner"
        trial["events"] -= 1
        with self.assertRaisesRegex(ValueError, "event count"):
            fixtures.verify(self.data)

    def test_corrupt_or_unordered(self):
        r = self.data["trials"][0]
        r["groups"] = "00" * 8 + r["groups"][16:]
        with self.assertRaisesRegex(ValueError, "trace digest"):
            fixtures.verify(self.data)
        r["trace"] = hashlib.sha256(bytes.fromhex(r["groups"])).hexdigest()
        with self.assertRaisesRegex(ValueError, "event order"):
            fixtures.verify(self.data)

    def test_truncated(self):
        self.data["trials"].pop()
        with self.assertRaises(ValueError):
            fixtures.verify(self.data)
