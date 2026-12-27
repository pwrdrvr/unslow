from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import unittest

import layout
import layout_report
import replay
from run import HERE, MODES


class Layouts(unittest.TestCase):
    def setUp(self):
        self.root = HERE / "layouts"
        self.meta = json.loads((self.root / "build.json").read_text())
        self.rows = replay.read(self.root / "windows.jsonl.gz")
        self.limit = int((self.root / "tw_limit").read_text())

    def verify(self):
        return layout_report.verify(self.rows, self.meta, HERE.parents[2], self.limit)

    def test_balance_and_replay(self):
        windows = self.verify()
        self.assertEqual(len(windows), 400)
        positions = Counter((r["mode"], r["held"], r["arm"], r["layout"], r["position"])
                            for r in self.rows)
        self.assertEqual((len(positions), set(positions.values())), (200, {2}))
        docs = list(layout_report.changes(windows))
        self.assertEqual(len(docs), 10 * len(MODES) * 2 * 9)
        self.assertTrue(all(r["pairs"] == 10 for r in docs))
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            layout_report.report(windows)
        self.assertEqual(out.getvalue(), (self.root / "effects.csv").read_text())

    def test_wrong_driver(self):
        self.rows[0]["layout"] = "separate"
        self.assertRaisesRegex(ValueError, "wrong driver", self.verify)

    def test_missing_final_process(self):
        self.rows.pop()
        self.assertRaisesRegex(ValueError, "incomplete", self.verify)

    def test_pressure_at_boundary(self):
        self.rows[40]["tw_before"] = self.limit // 10
        self.assertRaisesRegex(ValueError, "headroom", self.verify)

    def test_mismatched_application(self):
        self.meta["source"] = "0" * 64
        self.assertRaisesRegex(ValueError, "application", self.verify)

    def test_swapped_runtimes(self):
        self.rows[-1]["binary"] = self.meta["engine"][
            "unslow" if self.rows[-1]["arm"] == "tokio" else "tokio"
        ]
        self.assertRaisesRegex(ValueError, "identity", self.verify)
