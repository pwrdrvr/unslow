"""Link and exercise original Tokio integration test targets, one process per file.

Run only in a disposable test environment. These are upstream Rust tests, including
processes, signals, file descriptors, resource limits and localhost sockets.
"""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import tomllib

from stage import sources

ARMS = ("stock", "owner")
GROUPS = ("tests", "apps")
RESULT = re.compile(
    r"^test (.+?)(?: - should panic)? \.\.\. (ok|FAILED|ignored)(?:, .*)?$", re.M
)
SUMMARY = re.compile(
    r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;", re.M
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def call(command, cwd, timeout):
    start = time.monotonic()
    with subprocess.Popen(
        command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, start_new_session=True
    ) as child:
        try:
            data, _ = child.communicate(timeout=timeout)
            status = child.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            data, _ = child.communicate()
            status = "timeout"
    return status, data.decode(errors="replace"), round(time.monotonic() - start, 3)


def results(names, output, code):
    """Do not credit tests which never started, including after a process abort."""
    outcome = {}
    for name, status in RESULT.findall(output):
        if name not in names or name in outcome:
            raise ValueError(f"unexpected or duplicate case {name}")
        outcome[name] = status
    counts = Counter(outcome.values())
    summary = SUMMARY.findall(output)
    if summary:
        if len(summary) != 1 or list(map(int, summary[0])) != [
            counts["ok"], counts["FAILED"], counts["ignored"]
        ] or len(outcome) != len(names):
            raise ValueError("inconsistent libtest result")
    elif code == 0:
        raise ValueError("missing libtest summary")
    if code == 0 and counts["FAILED"]:
        raise ValueError("successful exit with failed cases")
    for name in names:
        if name not in outcome:
            started = re.search(r"^test " + re.escape(name) + r"(?: - should panic)? \.\.\. ", output, re.M)
            outcome[name] = ("timeout" if code == "timeout" else "aborted") if started else "unrun"
    return outcome


def build(tree, arm, out):
    command = [
        "cargo", "build", "--locked", "--tests", "--keep-going", "--message-format=json",
        "-p", f"parity-{arm}-tests", "-p", f"parity-{arm}-apps",
    ]
    env = dict(os.environ, RUSTFLAGS="--cfg tokio_unstable")
    path = out / f"{arm}.build.jsonl"
    with path.open("x") as stdout, (out / f"{arm}.stderr").open("x") as stderr:
        code = subprocess.run(command, cwd=tree, env=env, stdout=stdout, stderr=stderr).returncode
    print(arm, "build returned", code, flush=True)
    return path


def artifacts(tree, path, arm):
    executables = {}
    errors = defaultdict(set)
    expected = set()
    for group in GROUPS:
        package = f"{arm}-{group}"
        spec = tomllib.loads((tree / package / "Cargo.toml").read_text())
        expected.update((package, target["name"]) for target in spec["test"])
    with path.open() as stream:
        for d in map(json.loads, stream):
            t = d.get("target", {})
            if t.get("kind") != ["test"]:
                continue
            pkg = Path(d["manifest_path"]).parent.name
            key = pkg, t["name"]
            if key not in expected:
                continue
            if d["reason"] == "compiler-artifact" and d.get("executable"):
                executable = Path(d["executable"]).resolve()
                if key in executables or not executable.is_relative_to(tree / "target"):
                    raise ValueError(f"unexpected test binary {key}")
                executables[key] = executable
            elif d["reason"] == "compiler-message" and d["message"]["level"] == "error":
                errors[key].add(d["message"]["message"])
    missing = expected.difference(executables, errors)
    if missing or errors.keys() & executables.keys():
        raise ValueError(f"incomplete build diagnostics {sorted(missing)[:4]}")
    for key in sorted(expected):
        yield key, executables.get(key), sorted(errors.get(key, []))


def exercise(tree, out, package, name, binary, timeout):
    fixture = tree / "source" / ("tokio" if package.endswith("-tests") else "tests-integration")
    code, listing, _ = call([binary, "--list", "--format", "terse"], fixture, 10)
    if code != 0:
        raise ValueError(f"list failed {name} {code} {listing[-300:]}")
    lines = listing.splitlines()
    names = [s.removesuffix(": test") for s in lines if s.endswith(": test")]
    if len(set(names)) != len(names) or len(names) != len(lines):
        raise ValueError(f"unrecognized list {name} {listing[:100]}")
    if not names:
        return dict(status="empty", cases={})
    command = [binary, "--test-threads=1", "--color=never"]
    code, output, seconds = call(command, fixture, timeout)
    log = out / f"{package}.{name}.log"
    log.write_text(output)
    cases = results(names, output, code)
    # A blocked or aborting case must not hide the rest of a file. Never
    # re-run a started case to replace its result. Keep every process log,
    # exit and duration, including those of unsuccessful attempts.
    attempts = [dict(exit=code, seconds=seconds, log_sha256=sha(log))]
    remaining = [k for k, v in cases.items() if v == "unrun"]
    while remaining and len(remaining) < len(names):
        status, part, elapsed = call([*command, "--exact", *remaining], fixture, timeout)
        sublog = log.with_suffix(f".remaining{len(attempts)}.log")
        sublog.write_text(part)
        subset = results(remaining, part, status)
        attempts.append(dict(exit=status, seconds=elapsed, exact=remaining,
                             log_sha256=sha(sublog)))
        cases.update(subset)
        seconds += elapsed
        unrun = [k for k, v in subset.items() if v == "unrun"]
        if len(remaining) == len(unrun):
            break
        remaining = unrun
    status = "passed" if code == 0 and "ok" in cases.values() else (
        "ignored" if code == 0 else "timeout" if code == "timeout" else "failed"
    )
    return dict(status=status, cases=cases, exit=code, seconds=round(seconds, 3),
                log_sha256=sha(log), attempts=attempts)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    p.add_argument("--only", nargs="+")
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--artifacts", type=Path, help="Use an already-linked, matching local build log")
    args = p.parse_args()
    tree = args.tree.resolve()
    list(sources(tree / "source"))
    if args.timeout <= 0 or len(set(args.arms)) != len(args.arms):
        p.error("invalid timeout or duplicate arm")
    args.out.mkdir(parents=True, exist_ok=False)
    with (args.out / "cases.jsonl").open("x") as stream:
        for arm in args.arms:
            path = args.artifacts or build(tree, arm, args.out)
            counts, totals = Counter(), Counter()
            for (package, name), binary, errors in artifacts(tree, path, arm):
                if args.only and name not in args.only:
                    continue
                row = dict(package=package, target=name)
                if binary:
                    row.update(binary_sha256=sha(binary))
                    row.update(exercise(tree, args.out, package, name, binary, args.timeout))
                    totals.update(row["cases"].values())
                else:
                    row.update(status="compile_error", errors=errors)
                counts[row["status"]] += 1
                print(json.dumps(row, sort_keys=True), file=stream, flush=True)
                if row["status"] in {"failed", "timeout"}:
                    print(package, name, row["status"], Counter(row["cases"].values()), flush=True)
            if not counts:
                raise ValueError("no matching tests")
            print(arm, counts, totals, flush=True)
    # A completed inventory is not the same as a successful test suite.
    with (args.out / "cases.jsonl").open() as stream:
        problems = sum(d["status"] in {"compile_error", "failed", "timeout"}
                       for d in map(json.loads, stream))
    print("targets with problems", problems)
    return int(problems != 0)


if __name__ == "__main__":
    sys.exit(main())
