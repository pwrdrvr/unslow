"""Verify the exact failure locations, then vary only the library name in two assertions."""
from pathlib import Path
import json
import os
import subprocess
import sys

from exact import TEST, check, digest

LINES = {"current_thread": 55, "multi_thread": 93}
MARKER = 'assert!(trace.contains("tokio::task::yield_now"));'


def adjusted(text):
    for line in LINES.values():
        check(text.splitlines()[line - 1].strip() == MARKER, "source location")
    check(text.count(MARKER) == 2, "expected two hard-coded symbols")
    return text.replace(MARKER, 'assert!(trace.contains("::task::yield_now"));')


def run(source, folder):
    test = source / "tokio/tests/dump.rs"
    check(digest(test) == TEST, "original test digest")
    for arm in ("stock", "unslow"):
        out = folder / arm
        summary = json.loads((folder / f"{arm}.json").read_text())
        for key, line in LINES.items():
            log = (out / f"{key}.log").read_text()
            expect = "tokio" if arm == "stock" else "unslow"
            check(f"{expect}::task::yield_now" in log, "native symbol missing")
            if arm == "unslow":
                check(f"dump.rs:{line}:" in log and
                      'assertion failed: trace.contains("tokio::task::yield_now")' in log,
                      "unrelated failure")
                check(summary["outcomes"][key] == "failed", "inconsistent record")
        # The ordinary test binary and its source are left intact.
        # Keep the target name "dump" so the three application symbols
        # are checked exactly as before. Use a separate target directory.
        project = folder / f"{arm}-names"
        project.mkdir()
        manifest = (out / "Cargo.toml").read_text()
        prefix, sep, original = manifest.rpartition("path = ")
        check(sep and "tokio/tests/dump.rs" in original, "manifest")
        (project / "Cargo.toml").write_text(prefix + 'path = "adapted.rs"\n')
        (project / "Cargo.lock").write_bytes((out / "Cargo.lock").read_bytes())
        alt = project / "adapted.rs"
        alt.write_text(adjusted(test.read_text()))
        env = dict(os.environ, RUSTFLAGS="--cfg tokio_unstable", CARGO_TARGET_DIR=str(project / "target"))
        env.pop("CARGO_ENCODED_RUSTFLAGS", None)
        result = dict(program=arm, source=digest(alt), original_link=summary["tests_link"], checks={})
        for key in LINES:
            args = ["cargo", "test", "--frozen", "--test", "dump", "--",
                    "--exact", key, "--nocapture", "--test-threads=1"]
            check_run = subprocess.run(args, cwd=project, text=True, timeout=90, capture_output=True,
                                       env=env)
            log = check_run.stdout + check_run.stderr
            (out / f"names-{key}.log").write_text(log)
            check(check_run.returncode == 0 and "1 passed" in log, (arm, key, log[-250:]))
            result["checks"][key] = "passed"
        (folder / f"{arm}-names.json").write_text(json.dumps(result, sort_keys=True) + "\n")
        print(arm, result["checks"])


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
