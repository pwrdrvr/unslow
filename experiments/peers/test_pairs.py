import csv
import itertools
import sys
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
import pairs


class PeerTests(unittest.TestCase):
    def test_complete_orders(self):
        groups = {}
        with (HERE / "results/data.csv").open() as f:
            stream = csv.DictReader(f)
            for job in pairs.plan():
                block, pos, label, case, size, count = job
                rows = list(itertools.islice(stream, size))
                pairs.validate(rows, job)
                groups.setdefault((case, size, count), {}).setdefault(block, []).append(label)
            self.assertIsNone(next(stream, None))
        self.assertEqual(len(groups), 8)
        for blocks in groups.values():
            self.assertEqual({tuple(v) for v in blocks.values()}, set(itertools.permutations(pairs.ARMS)))

    def test_changed_observation(self):
        with (HERE / "results/data.csv").open() as f:
            row = next(csv.DictReader(f))
        job = next(pairs.plan())
        for field, value in (("mode", "local"), ("peer_start", row["requester_start"]),
                              ("first_local", "4"), ("checksum", "17"), ("setup_stall", "0"),
                              ("polls", "-1"), ("completion_ns", "0")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                pairs.validate([{**row, field: value}], job)

    def test_poll_count_does_not_encode_message_count(self):
        with (HERE / "results/data.csv").open() as f:
            row = next(csv.DictReader(f))
        pairs.validate([{**row, "polls": "2"}], next(pairs.plan()))


if __name__ == "__main__":
    unittest.main()
