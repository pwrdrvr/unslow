import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

import report
import run
from workloads import SUITES, expected


def fixture():
    plan = dict(select=["probe/ping"], workers=[4], blocks=8,
                scale=0.001, arms=["tokio", "unslow"], seed=73, smoke=False)
    header = dict(schema=1, plan=plan)
    data = []
    for job in run.schedule(plan):
        rows = []
        for arm in job["arms"]:
            row = run.key_for(job, arm)
            row.update(user_us=560 if arm == "unslow" else 800, sys_us=200, ops=job["rounds"],
                       switches=70, voluntary=20, involuntary=50, unix_calls=200, mach_calls=240,
                       primary=dict(count=job["rounds"], p50_ns=100, p95_ns=101, p99_ns=104,
                                    p999_ns=106, max_ns=110), wall_ns=1_000_000,
                       cumulative=dict(workers=4))
            rows.append(row)
        data.append(dict(job=job, rows=rows))
    return header, data


class TestLab(unittest.TestCase):
    def test_documented_commands_parse(self):
        root = Path(__file__).parent
        doc = (root / "README.md").read_text().replace(chr(92) + "\n", " ")
        commands = [shlex.split(line) for line in doc.splitlines()
                    if line.startswith("python3 -B run.py")]
        self.assertGreaterEqual(len(commands), 4)
        for _, *args in commands:
            # --plan exercises all argument and workload checks without building.
            subprocess.run([sys.executable, *args, "--plan"], cwd=root, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def test_inventory(self):
        self.assertEqual([len(SUITES[s]) for s in ("probe", "backlog", "rayon")], [35, 8, 35])
        self.assertEqual(expected("probe", "tiny", 4, 7), (22, 22, 0))
        self.assertEqual(expected("probe", "mixed", 4, 10), (640, 560, 80))
        self.assertEqual(expected("probe", "frames", 4, 10), (7680, 120, 0))
        self.assertEqual(expected("backlog", "saturated", 8, 1), (1024, 1024, 1024))
        self.assertEqual(expected("rayon", "tick-inside", 4, 5), (5, 5, 40))
        self.assertEqual(expected("bridge", "bimodal", 4, 100), (800, 700, 100))

    def test_all_orders_reversed(self):
        spec = dict(select=["*/*"], workers=[1, 4], blocks=4, smoke=False, scale=1, seed=12, arms=[])
        last = {}
        for job in run.schedule(spec):
            key = job["suite"], job["case"], job["workers"]
            if job["block"] % 2:
                self.assertEqual(job["arms"], last[key][::-1])
            last[key] = job["arms"]
        self.assertEqual(len(last), sum(map(len, SUITES.values())) * 2 - len(SUITES["control"]))

    def test_missing_trials_and_unmatched_results(self):
        header, data = fixture()
        for b in data:
            run.validate(b, b["job"])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "r"
            p.write_text("\n".join(map(json.dumps, [header, *data[:-1]])))
            self.assertRaises(ValueError, run.read, p)
            self.assertEqual(len(run.read(p, partial=True)[1]), 7)
        bundle = data[0]
        bundle["rows"].pop()
        self.assertRaises(ValueError, run.validate, bundle, bundle["job"])
        label = data[1]
        label["rows"][1]["primary"]["p95_ns"] = 50_000
        self.assertRaises(ValueError, run.validate, label, label["job"])
        data[2]["rows"][0]["ops"] -= 1
        self.assertRaises(ValueError, run.validate, data[2], data[2]["job"])

    def test_counts_and_digest(self):
        job = dict(suite="rayon", case="hot", rounds=2000, workers=4, arms=["rayon", "session"])
        rows = fixture()[1][0]["rows"]
        for i, (r, arm) in enumerate(zip(rows, job["arms"])):
            r.update(run.key_for(job, arm), result=i)
        self.assertRaises(ValueError, run.validate, dict(rows=rows, job=job), job)

    def test_http_lost_request(self):
        out = json.dumps(dict(count=30, cpu_ns=10, elapsed_ns=111, p50_ns=12, p99_ns=18,
                              start_late_p99_ns=2, max_ns=20))
        err = "usage [3,2,1,0]\np95 15\np999 19\npulse false\nspin false\ndriver_cpu 120\ndropped 2"
        key = dict(suite="http", case="bounded-relay", rounds=2, workers=4, arm="tokio")
        row = run.decode_http(out, err, key)
        run.check_row(row, key)
        self.assertAlmostEqual(report.cost(row)["drop_pct"], 6.25)
        row["dropped"] -= 1
        self.assertRaises(ValueError, run.check_row, row, key)

    def test_bridge_isolates_placement_and_executor(self):
        self.assertEqual(report.baseline("bridge", "unslow-home", "executor"), "tokio-home")
        self.assertEqual(report.baseline("bridge", "unslow-home", "placement"), "unslow-shared")
        self.assertEqual(report.baseline("bridge", "unslow-home", "combined"), "tokio-shared")

    def test_bounds_and_order(self):
        self.assertEqual(report.bounds(list(range(5))), (None, None))
        self.assertEqual(report.bounds(list(range(8))), (0, 7))
        self.assertEqual(report.bounds(list(range(12))), (2, 9))
        a, b = {"cpu": 100}, {"cpu": 70}
        self.assertEqual(report.comparison([(a, b, False)] * 8, "cpu", 5)["decision"], "uncertain")

    def test_savings_cannot_hide_tail_loss(self):
        header, data = fixture()
        def result():
            return next(r for r in report.summarize(header, data) if r["arm"] == "unslow")
        self.assertEqual(result()["cpu_delta"], -24)
        self.assertEqual(result()["verdict"], "win")
        for b in data:
            for row in b["rows"]:
                if row["arm"] == "unslow":
                    row["primary"].update(p99_ns=250, p999_ns=300, max_ns=360)
        self.assertEqual(result()["verdict"], "tradeoff")
        header["plan"]["smoke"] = True
        self.assertEqual(result()["verdict"], "smoke only")

    def test_pair_ratios_and_strata(self):
        pairs = [({"wall": 10}, {"wall": 20}, True), ({"wall": 300}, {"wall": 900}, False)]
        self.assertEqual(report.comparison(pairs, "wall", 5)["delta"], 150)


if __name__ == "__main__":
    unittest.main()
