"""Check the public data and the claims that depend on both acquisitions."""
from collections import Counter
import unittest

import exposure
import repeat
import width


class Archive(unittest.TestCase):
    def test_same_clients(self):
        first, second = [repeat.inventory(home / "results") for home in (repeat.LAB, repeat.HERE)]
        self.assertEqual(first.keys(), second.keys())
        self.assertEqual(Counter((k[0], first[k] == second[k]) for k in first),
                         {("stock", True): 30, ("owner", False): 30})

    def test_repeated_results(self):
        first, second = [repeat.read_grid(home / "results") for home in (repeat.LAB, repeat.HERE)]
        records = list(repeat.compare(first, second))
        self.assertEqual(len(records), 159)
        probes = [r for r in records if r["suite"] == "probes"]
        self.assertEqual(len(probes), 128)
        self.assertEqual(Counter(r["repeat"] for r in probes),
                         dict(Gain=5, Inside=4, Within=10, Open=71, Loss=38))
        self.assertEqual(Counter(r["repeat"] for r in probes if r["repeat_cpu_wall"]),
                         dict(Gain=5, Within=7, Open=11, Loss=7))
        self.assertEqual(sum(r["repeat_cpu_wall"] == r["original_cpu_wall"] == 1 for r in probes), 27)
        common = {(r["case"], int(r["workers"])) for r in probes
                  if r["original"] == r["repeat"] == "Gain"}
        self.assertEqual(common, {("cancel", 4), ("tree", 2), ("watchdog", 2)})
        self.assertEqual(sum(r["original"] == r["repeat"] == "Loss" for r in probes), 25)
        self.assertEqual(sum(bool(r["repeated_losses"]) for r in probes), 21)

    def test_width_and_exposure(self):
        for program in (exposure, width):
            path = repeat.HERE / "results" / (program.__name__ + ".csv")
            self.assertEqual(repeat.capture(program.render), path.read_bytes())

    def test_filters_preserve_missing_data(self):
        rows = repeat.load(repeat.HERE / "results" / "exposure.csv")
        groups = [r for r in rows if r["run"] == "repeat"]
        for suite, expected in (("probes", (768, 578, 210)), ("http", (288, 91, 2))):
            seen = [sum(int(r["pairs"]) for r in groups if r["subset"] == mode
                        and r["suite"] == suite) for mode in exposure.FILTERS]
            self.assertEqual(tuple(seen), expected)
        empty = [r for r in groups if r["suite"] == "probes" and r["subset"] == "zero_ticks"
                 and not int(r["pairs"])]
        self.assertEqual(len(empty), 46)
        self.assertTrue(any(r["case"] == "chain" and r["workers"] == "4" for r in empty))
        self.assertTrue(all(not r["cpu_change_pct"] for r in empty))

    def test_equal_width_different_pollers(self):
        records = repeat.load(repeat.HERE / "results" / "width.csv")
        probes = {(r["case"], r["program"]): r for r in records
                  if r["run"] == "repeat" and r["workers"] == "4"}
        for name in ("unslow", "stock"):
            self.assertEqual(probes["cpu", name]["all_participated"], "6")
        self.assertEqual(probes["chain", "unslow"]["one_poller"], "6")
        self.assertEqual(probes["chain", "stock"]["all_participated"], "6")
