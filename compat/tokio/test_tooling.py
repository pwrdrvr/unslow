"""Check the independent Python inventory without needing the upstream sources."""
import json
import unittest

from tooling import EXPECTED, validate


class Tooling(unittest.TestCase):
    def setUp(self):
        self.frozen = json.loads(EXPECTED.read_text())

    def test_original_error_stays_visible(self):
        self.assertEqual(validate(self.frozen), {"ok": 116, "error": 1})
        self.assertEqual(self.frozen["diagnostics"], {
            "test_submission_blocks.Submissions.test_work_and_width":
                "ValueError: invalid or mismatched work"
        })

    def test_error_cannot_disappear_without_a_changed_report(self):
        self.frozen["diagnostics"].clear()
        with self.assertRaisesRegex(ValueError, "failure details"):
            validate(self.frozen)

    def test_missing_case(self):
        self.frozen["cases"].pop("test_usage.Usage.test_rates_and_bounds")
        with self.assertRaisesRegex(ValueError, "different set"):
            validate(self.frozen)

    def test_unknown_outcome(self):
        self.frozen["cases"]["test_usage.Usage.test_rates_and_bounds"] = "started"
        with self.assertRaisesRegex(ValueError, "unrecognized"):
            validate(self.frozen)
