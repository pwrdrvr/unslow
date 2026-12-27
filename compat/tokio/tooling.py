"""Reproduce the pinned scheduler's Python checks independently of Rust execution."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from stage import HERE, REV, entries, sha, sources

EXPECTED = HERE / "results/tooling.json"
SUBDIR = Path("benches/scheduler")


def cases(suite):
    import unittest

    for entry in suite:
        if isinstance(entry, unittest.TestSuite):
            yield from cases(entry)
        else:
            yield entry.id()


def run_here():
    # Isolate top-level module names like run, compare, and report.
    import unittest

    sys.path.insert(0, str(Path.cwd()))
    suite = unittest.defaultTestLoader.discover(".")
    records = {name: "ok" for name in cases(suite)}
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    if len(records) != result.testsRun:
        raise ValueError("duplicate or missing case")
    for status, items in (("error", result.errors), ("failed", result.failures),
                          ("skipped", result.skipped), ("expected_failure", result.expectedFailures)):
        for test, _ in items:
            records[test.id()] = status
    for test in result.unexpectedSuccesses:
        records[test.id()] = "unexpected_success"
    diagnostics = {test.id(): text.strip().splitlines()[-1]
                   for test, text in result.errors + result.failures}
    print(json.dumps(dict(cases=records, diagnostics=diagnostics), sort_keys=True))


def validate(snapshot):
    if snapshot["revision"] != REV:
        raise ValueError("source revision")
    modules = {Path(name).stem for name, _ in entries()
               if Path(name).parent == SUBDIR and Path(name).match("test_*.py")}
    results = snapshot["cases"]
    if len(modules) != 21 or {name.split(".")[0] for name in results} != modules:
        raise ValueError("different set of test modules")
    if len(results) != 117 or not all(name.count(".") >= 2 for name in results):
        raise ValueError("different set of tests")
    if set(results.values()) - {"ok", "error", "failed", "skipped", "expected_failure",
                                "unexpected_success"}:
        raise ValueError("unrecognized test outcome")
    if set(snapshot["diagnostics"]) != {k for k, v in results.items() if v in ("error", "failed")}:
        raise ValueError("failure details")
    return Counter(results.values())


def collect(source):
    # Never run arbitrary neighboring files from a working checkout. Copy
    # only verified inputs, and verify the copies before loading the suite.
    target = HERE.parents[1] / "target"
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        root = Path(tmp)
        checksums = dict(entries())
        for name, original in sources(source):
            if Path(name).parent != SUBDIR or not name.endswith(".py"):
                continue
            staged = root / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, staged)
            if sha(staged) != checksums[name]:
                raise ValueError(f"copy mismatch for {name}")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); "
                "import tooling; tooling.run_here()")
        command = [sys.executable, "-I", "-B", "-c", code, str(HERE)]
        runner = subprocess.run(command, cwd=root / SUBDIR, env=dict(os.environ, TMPDIR=tmp),
                                stdout=subprocess.PIPE, timeout=90, check=True, text=True)
        snapshot = {"revision": REV, **json.loads(runner.stdout)}
        validate(snapshot)
        return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("--verify", action="store_true",
                        help="require the exact pinned outcomes, including the known error")
    args = parser.parse_args()
    if args.source is None:
        parser.error("pass the staged source directory")
    snapshot = collect(args.source)
    if args.verify:
        if snapshot != json.loads(EXPECTED.read_text()):
            raise SystemExit("pinned outcome changed")
        print(dict(validate(snapshot)))
    else:
        print(json.dumps(snapshot, indent=2, sort_keys=True))
        if set(snapshot["cases"].values()) != {"ok"}:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
