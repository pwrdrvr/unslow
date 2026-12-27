import unittest

from replay import HERE, read, validate


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.report = read(HERE, "unslow")
        self.names = read(HERE, "unslow-names")

    def verify(self):
        validate("unslow", self.report, self.names)

    def test_both_arms(self):
        self.verify()
        validate("stock", read(HERE, "stock"), read(HERE, "stock-names"))

    def test_ignored_failed_frame(self):
        self.report["runs"][-1]["frames"][1][3] = False
        self.assertRaisesRegex(ValueError, "wait stack", self.verify)

    def test_partial_signals(self):
        self.report["runs"].pop()
        self.assertRaisesRegex(ValueError, "signal count", self.verify)

    def test_hiding_a_failure(self):
        self.report["outcomes"]["multi_thread"] = "passed"
        self.assertRaisesRegex(ValueError, "original outcomes", self.verify)

    def test_unrelated_names_report(self):
        self.names["original_link"] = self.report["app_link"]
        self.assertRaisesRegex(ValueError, "original test link", self.verify)

    def test_adjusted_timeout(self):
        self.names["checks"]["current_thread"] = "timeout"
        self.assertRaisesRegex(ValueError, "variant outcomes", self.verify)


if __name__ == "__main__":
    unittest.main()
