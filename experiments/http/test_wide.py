import copy
from collections import Counter, defaultdict
import itertools
import unittest

import report
import run
from wide import plan, runner


class Panel(unittest.TestCase):
    def test_roles_are_split_at_core_boundaries(self):
        for n in (16, 32):
            cores = plan.parse_topology("# CPUs\n" + "\n".join(f"{i},{i % n},0" for i in range(32)))
            masks = plan.layout(cores)
            split = masks["split"]
            self.assertEqual([len(split[k]) for k in ("server", "client", "prices")], [16, 12, 4])
            self.assertCountEqual(sum(split.values(), []), range(32))
            for g in cores:
                self.assertTrue(any(set(g) <= set(m) for m in split.values()))
            self.assertCountEqual(masks["shared"]["server"], range(32))
            self.assertCountEqual(masks["client32"]["client"], range(32))
            self.assertEqual(masks["proxy8"]["server"], list(range(8)))
            self.assertEqual(masks["repeat4"]["prices"], [7])
        for bad in ([], [[i] for i in range(31)], [[i, i] for i in range(16)]):
            with self.assertRaises(ValueError):
                plan.layout(bad)

    def test_balanced_independent_sequences(self):
        for stage in plan.PANELS:
            schedules = []
            for seed in plan.SEEDS:
                seq = defaultdict(lambda: defaultdict(list))
                rows = list(plan.cases(stage, seed))
                for s in rows:
                    seq[s["panel"], s["case"]][s["block"]].append(s["arm"])
                    self.assertFalse(s["smoke"])
                    if "jobs" in s:
                        self.assertEqual(s["jobs"] % s["lanes"], 0)
                self.assertEqual(len(seq), sum(map(len, plan.PANELS[stage].values())))
                for (p, _), blocks in seq.items():
                    arms = plan.arms(p)
                    self.assertEqual(len(blocks), plan.blocks(stage))
                    for order in blocks.values():
                        self.assertCountEqual(order, arms)
                    for col in zip(*blocks.values(), strict=True):
                        self.assertEqual(Counter(col), Counter(arms * (len(blocks) // len(arms))))
                    counts = Counter(
                        pair for b in blocks.values() for pair in itertools.pairwise(b)
                    )
                    self.assertEqual(len(counts), len(arms) * (len(arms) - 1))
                    self.assertEqual(len(set(counts.values())), 1)
                schedules.append([(s["arm"], s["case"]) for s in rows])
            self.assertNotEqual(*schedules)

    def test_preserves_the_original_work(self):
        for spec in plan.cases("traffic", plan.SEEDS[0]):
            if spec["panel"] == "repeat4":
                (original,) = [
                    r
                    for r in run.plan("oha", 1)
                    if (r["case"], r["server"]) == (spec["case"], spec["server"])
                ]
                for k, v in original.items():
                    if k not in ("position", "panel", "block"):
                        self.assertEqual(spec[k], v)

    def test_rejects_bad_results_even_when_counts_match(self):
        spec = next(s for s in plan.cases("server", plan.SEEDS[0]) if s["case"] == "upload")
        old = next(
            row
            for row in report.read_panel(report.HERE / "results", "pool")
            if row["spec"]["case"] == "upload"
        )
        cores = [[i] for i in range(32)]
        row = copy.deepcopy(old)
        row.update(
            machine=dict(arch="x86_64", cores=cores),
            spec=spec,
            masks=plan.masks(cores, spec["panel"]),
        )
        row["web"]["connections"] = spec["lanes"]
        row["load"]["warm"] = spec["lanes"] * 8
        row["web"]["calls"] = row["load"]["jobs"] + row["load"]["warm"]
        runner.validate(row, spec)
        for key in ("received", "ids", "p999_ns"):
            bad = copy.deepcopy(row)
            bad["load"][key] = 0
            with self.assertRaises(ValueError):
                runner.validate(bad, spec)
        with self.assertRaises(ValueError):
            runner.validate(dict(row, masks=old["masks"]), spec)
        with self.assertRaises(ValueError):
            runner.validate(row, dict(spec, position=99))
        with self.assertRaises(ValueError):
            runner.read([], "server", plan.SEEDS[0])
