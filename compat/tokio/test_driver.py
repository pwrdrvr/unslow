"""Validate the setup-only study independently of the measured outcomes."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import driver


class DriverTests(unittest.TestCase):
    def test_setup_is_narrow(self):
        method = "tokio::runtime::Builder::new_multi_thread()"
        inner = "async { unmodified_service().await }"
        source = (f"let rt = {method}\n            .build()\n            .unwrap();\n"
                  f"rt.block_on({inner});\n")
        result = driver.revise(source)
        self.assertIn("Builder::new_current_thread()", result)
        self.assertIn("crate::one_driver::Driver::start(rt)", result)
        self.assertEqual(result.count(inner), 1)
        self.assertNotIn(method, result)
        for wrong in (source * 2, source.replace(method, "other")):
            with self.assertRaises(ValueError):
                driver.revise(wrong)

    def test_plan_balances_placements(self):
        for mode in ("probes", "http"):
            service = SimpleNamespace(CASES=[("fake", 10, 1)])
            with patch.dict(sys.modules, service=service):
                jobs = list(driver.jobs(mode, 0, 8))
                self.assertEqual(jobs, list(driver.jobs(mode, 0, 4)) + list(driver.jobs(mode, 4, 4)))
            for case in {j[2] for j in jobs}:
                chosen = [j for j in jobs if j[2] == case]
                self.assertEqual({j[1] for j in chosen}, {1})
                for arm in driver.ARMS:
                    for code in driver.MODES:
                        self.assertEqual(sorted(j[5] for j in chosen if j[3:5] == (arm, code)),
                                         [0, 0, 1, 1, 2, 2, 3, 3])

    def test_reconstructs_both_shared_sources(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)
            folder = source / "benches/examples"
            folder.mkdir(parents=True)
            manifest = {}
            for name in driver.APPS.values():
                text = (f"// {name}\nlet rt = tokio::runtime::Builder::new_multi_thread()\n"
                        "            .build()\n            .unwrap();\n")
                (folder / (name + ".rs")).write_text(text)
                manifest[name + "_shared.rs"] = driver.sha256(driver.revise(text).encode()).hexdigest()
            driver.check_source(source, manifest)
            manifest["scheduler_probe_shared.rs"] = manifest["scheduler_service_shared.rs"]
            with self.assertRaisesRegex(ValueError, "modified setup"):
                driver.check_source(source, manifest)

    def test_shared_rows_keep_the_control_client(self):
        case = ("relay", 1, 1)
        controls = {}
        codes = {key: str(i) * 64 for i, key in enumerate(
            ((arm, code) for arm in driver.ARMS for code in driver.MODES), start=1)}
        name = driver.APPS["http"]
        controls[driver.HELPER] = driver.sha(driver.HERE / driver.HELPER)
        controls[name + ".rs"] = dict(driver.entries())[f"benches/examples/{name}.rs"]
        for key, digest in codes.items():
            arm, code = key
            controls[f"bin/{arm}/{name}" + ("_shared" if code == "narrow" else "")] = digest
        service = SimpleNamespace(CASES=[case], costs=lambda row: {})
        with patch.dict(sys.modules, service=service, matrix=SimpleNamespace(), gate=SimpleNamespace()):
            rows = [dict(rep=r, position=p, workers=1, platform="linux", host_ticks=1, steal_ticks=0,
                         variant="base" if a == "stock" else "candidate", flavor=driver.MODES[m],
                         source=driver.REV, binary_sha256=codes[a, m], client_sha256=codes["stock", "probe"],
                         case="relay", rate=1, lanes=1, smoke=False, p999=8, start_late_p99_ns=1,
                         cpu_ns=6, driver_cpu_ns=4, count=2, usage=[0]*4, user=0, sys=0, vol=0, invol=1)
                    for r, _, _, a, m, p in driver.jobs("http", 0, 4)]
            groups = driver.verify(controls, "http", rows, 4)
            self.assertTrue(all(g[0]["combined_cpu_ns/op"] == 5 for g in groups.values()))
            with self.assertRaises(ValueError):
                driver.verify(controls, "http", rows[:-1], 4)
            with self.assertRaisesRegex(ValueError, "accounting"):
                driver.verify(controls, "http", [dict(row, user=-1) for row in rows], 4)
            rows[3]["client_sha256"] = codes["stock", "narrow"]
            with self.assertRaisesRegex(ValueError, "client"):
                driver.verify(controls, "http", rows, 4)
