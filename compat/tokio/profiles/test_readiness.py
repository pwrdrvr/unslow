"""Guards for the ten-yield check and the separate delayed observer."""
import copy
import unittest

from replay_readiness import HERE, observations, read, summary
from readiness import N


class Readiness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = list(read(HERE / "after.jsonl.gz"))

    def test_partial_order(self):
        with self.assertRaises(ValueError):
            summary(self.data[:-1])

    def test_other_name(self):
        data = copy.deepcopy(self.data)
        data[0]["name"] = data[0]["name"].split("::")[-1]
        with self.assertRaisesRegex(ValueError, "test order"):
            summary(data)

    def test_binary_change(self):
        data = copy.deepcopy(self.data)
        data[-1]["binary"] = "1" * 64
        with self.assertRaisesRegex(ValueError, "linked binary"):
            summary(data)

    def test_wait_without_record(self):
        with self.assertRaisesRegex(ValueError, "delayed"):
            observations(dict(outcomes={"before": N - 1, "later": 1}, waits=[]))

    def test_censored_is_separate(self):
        outcomes = dict(before=N - 1, censored=1)
        waits = [["censored", 250_000_000]]
        self.assertEqual(observations(dict(outcomes=outcomes, waits=waits)), outcomes)
        with self.assertRaisesRegex(ValueError, "delayed"):
            observations(dict(outcomes=outcomes, waits=[["later", 250_000_000]]))

    def test_mixed_modes(self):
        with self.assertRaisesRegex(ValueError, "unmodified run"):
            summary(self.data, binaries={})

    def test_wrong_count(self):
        with self.assertRaisesRegex(ValueError, "invalid outcomes"):
            observations(dict(outcomes={"before": N - 1}, waits=[]))


if __name__ == "__main__":
    unittest.main()
