"""Recompute fixed-work controls and ensure the layout study only changes setup."""
import contextlib
import io
import itertools
import json
import unittest

import layout
import pilots
import replay
from run import ARMS, HERE, MODES


def capture(func, *args):
    output = io.StringIO()
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(output):
        func(*args)
    return output.getvalue()


class Inputs(unittest.TestCase):
    def test_ordinary(self):
        body = replay.source_id(HERE / "accept.rs", HERE.parents[2] / "examples/shared/usage.rs")
        meta = json.loads((HERE / "build.json").read_text())
        rows = replay.read(HERE / "windows.jsonl.gz")
        checked = replay.verify(rows, meta, body, limit=int((HERE / "tw_limit").read_text()))
        self.assertEqual(capture(replay.report, checked, 24), (HERE / "effects.csv").read_text())
        self.assertEqual(sum(r["count"] for r in rows), 393216)
        self.assertEqual([sum(r["ten_yields"] for r in rows if r["held"] == h and r["arm"] == a)
                          for h, a in itertools.product((0, 3), ARMS)], [2480, 13070, 0, 16269])

    def test_pilots(self):
        self.assertEqual(capture(pilots.main), (HERE / "pilots/report.txt").read_text())

    def test_same_application(self):
        start = "async fn one("
        stop = "async fn run("
        original = (HERE / "accept.rs").read_text()
        changed = layout.source()
        self.assertEqual(original[original.index(start):original.index(stop)],
                         changed[changed.index(start):changed.index(stop)])

    def test_pair_order(self):
        planned = list(layout.schedule())
        self.assertEqual(len(planned), 400)
        for h, m in itertools.product((0, 3), MODES):
            group = [r for r in planned if r[1:3] == (h, m)]
            for left, right in itertools.combinations(layout.SETUPS, 2):
                a, b = [[x[3] for x in group if x[-2:] == variant] for variant in (left, right)]
                self.assertEqual(sorted(a), sorted(list(range(5)) * 2))
                self.assertEqual(sum(i < j for i, j in zip(a, b, strict=True)), 5)
