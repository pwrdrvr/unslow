"""Offline validation for the published study and process-level summaries."""
import csv
import unittest

import results


class Study(unittest.TestCase):
    def setUp(self):
        with (results.ROOT / "amd" / "pinned.csv").open() as file:
            self.rows = list(csv.DictReader(file))

    def test_all_recorded_builds_and_placements(self):
        for host in results.HOSTS:
            for placement in ("pinned", "all"):
                source = results.ROOT / host / (placement + ".csv")
                with self.subTest(host=host, placement=placement), source.open() as file:
                    entries = list(results.compare(list(csv.DictReader(file))))
                    self.assertEqual(len(entries), 63)
                    self.assertTrue(all(row["jobs_sec_ratio"] == 1
                                        for row in entries if row["engine"] == "tokio"))

    def test_mac_also_has_all_six_orders_and_darwin_counters(self):
        with (results.ROOT / "m2" / "all.csv").open() as file:
            entries = list(results.compare(list(csv.DictReader(file))))
        self.assertEqual(len(entries), 63)
        for row in entries:
            self.assertGreaterEqual(row["mach_calls"], 0)
            self.assertGreaterEqual(row["unix_calls"], 0)

    def test_exclude_truncated_or_reordered_study(self):
        for key, value in (("trial", "6"), ("budget", "8"), ("profile", "echo")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                results.check([r for r in self.rows if r[key] != value])
        for r in self.rows:
            r["position"] = str(4 - int(r["position"]))
        with self.assertRaisesRegex(ValueError, "order"):
            results.check(self.rows)

    def test_preserve_extrema_and_ratio_direction(self):
        entries = list(results.compare(self.rows, "unslow1"))
        sample = next(r for r in entries if r["profile"] == "chain" and
                      r["engine"] == "unslow4" and r["budget"] == 8)
        self.assertAlmostEqual(sample["jobs_sec_ratio"], 0.693, places=3)
        self.assertLessEqual(sample["p999_ns_min"], sample["p999_ns"])
        self.assertGreaterEqual(sample["p999_ns_max"], sample["p999_ns"])


if __name__ == "__main__":
    unittest.main()
