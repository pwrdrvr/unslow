"""Run the original build-only fixtures with both clients requesting rt + macros."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fixtures
from report import require


def run(source, root, runtime):
    fixtures.stage(source.resolve(), root, runtime)
    manifest = root / "fixtures-macros-owner/Cargo.toml"
    original = manifest.read_text()
    prev = 'rt = ["tokio/tokio"]'
    require(original.count(prev) == 1, "changed original adapter")
    manifest.write_text(original.replace(prev, 'rt = ["tokio/rt", "tokio/macros"]'))
    env = dict(os.environ, CARGO_INCREMENTAL="0", CARGO_TERM_COLOR="never")
    for key in ("CARGO_TARGET_DIR", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "TRYBUILD"):
        env.pop(key, None)
    results = {}
    for arm in fixtures.ARMS:
        checks = {}
        for name, args in (("rt", ["--no-default-features", "--features", "rt"]), ("full", [])):
            cmd = ["cargo", "test", "--locked", "-p", "fixtures-macros-" + arm, "--test", "macros", *args]
            result = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=240, env=env, text=True)
            (root / f"{arm}-{name}.log").write_text(result.stdout)
            cases = re.findall(r"^test (tests/(?:pass|fail)/[\w-]+\.rs) .*?\.\.\. (\w+)",
                               result.stdout, re.M)
            require(len(cases) == len(dict(cases)) == (3 if args else 12), result.stdout[-1600:])
            require((result.returncode == 0) == all(s == "ok" for _, s in cases), "status")
            checks[name] = dict(cases)
            print(arm, name, cases, flush=True)
        results[arm] = checks
    (root / "compile.json").write_text(json.dumps(results, sort_keys=True, indent=2) + "\n")
    require(results["stock"] == results["owner"], "different compile outcomes")
    require(results["owner"]["rt"]["tests/fail/macros_core_no_default.rs"] == "ok",
            "missing rt-multi-thread was not diagnosed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.source, args.output.resolve(), args.runtime.resolve())
