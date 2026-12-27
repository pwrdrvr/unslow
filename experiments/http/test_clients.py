"""Offline checks for the upstream load-generator controls."""

from collections import Counter
import json
from pathlib import Path
import tempfile
import tomllib
import unittest

from oha import build, clients
import calls
import report
import run
import screen

ARCHIVE = build.HERE / "results"


class Client(unittest.TestCase):
    def test_same_dependencies(self):
        reference = build.HERE / "tokio.lock"
        port = build.HERE / "unslow.lock"
        self.assertEqual(build.graph(reference), build.graph(port))
        for path, dep in ((reference, "tokio"), (port, "unslow")):
            packages = tomllib.loads(path.read_text())["package"]
            self.assertEqual(["1.55.0"], [p["version"] for p in packages if p["name"] == "tokio"])
            lock = next(p for p in packages if p["name"] == "oha")
            self.assertEqual(lock["dependencies"].count(dep), 1)
            self.assertEqual(lock["version"], "1.5.0")

    def test_reject_stock_in_owner(self):
        info = json.loads((ARCHIVE / "identity.json").read_text())
        info["arms"]["U"]["identity"] = info["arms"]["T"]["identity"]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / "identity.json").write_text(json.dumps(info))
            with self.assertRaises(ValueError):
                clients.identities(path)

    def test_counts_and_checks(self):
        manifest = clients.identities(ARCHIVE)
        self.assertEqual(set(manifest), set(build.VARIANTS))
        self.assertEqual(len(set(a["main"] for a in manifest.values())), 3)
        rows = []
        for panel, count in zip(clients.MODES, (192, 96, 64), strict=True):
            fresh = clients.read(ARCHIVE, panel)
            self.assertEqual(count, len(fresh))
            combos = Counter((r["spec"]["variant"], r["spec"]["position"]) for r in fresh)
            self.assertEqual(len(set(combos.values())), 1)
            rows.extend(fresh)
        self.assertEqual(sum(r["load"]["jobs"] for r in rows), 6209536)
        self.assertEqual(len({r["binaries"]["application"] for r in rows}), 1)
        tables = {
            "pairs": report.paired(rows, grouping=clients.groups),
            "screen": screen.evaluate(rows, grouping=clients.groups),
        }
        for name, output in tables.items():
            self.assertEqual(
                (ARCHIVE / (name + ".csv")).read_bytes(), report.table(output).encode()
            )

    def test_server_and_driver(self):
        root = report.HERE / "results/placement"
        server = report.read_panel(root, "web4")[0]["binaries"]["application"]
        calls.check(root / "calls.csv", server)
        for panel in clients.MODES:
            for row in clients.read(ARCHIVE, panel):
                self.assertEqual(row["binaries"]["application"], server)
                self.assertEqual(row["spec"]["server"], "tokio")
                self.assertEqual(row["masks"]["client"], [4] if panel == "client-1" else [4, 5, 6])
                self.assertEqual(row["masks"], run.cpus(row["spec"]))


if __name__ == "__main__":
    unittest.main()
