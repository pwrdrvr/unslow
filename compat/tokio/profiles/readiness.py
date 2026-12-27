"""Test two unchanged readiness cases, or observe the socket after the ten-yield cutoff."""
import argparse
from collections import Counter
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from report import require
from stage import stage

ARMS = ("stock", "published", "candidate")
PREFIX = "threaded_scheduler_4_threads::"
CASES = [PREFIX + kind + "yield_defers_until_park" for kind in ("coop_", "")]
INPUT = Path("tokio/tests/rt_common.rs")
SOURCE = "2a004048490d779a5703a492632646efd34666b39bb63a62c6f7eec3d01e2018"
N = 64


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def diagnostic(source):
    """Copy the builder and one attempt. Add observation only after the limit."""
    require(sha(source) == SOURCE, "pinned input")
    text = source.read_text()
    start = text.index("const NUM_WORKERS: usize = 4;")
    builder = text[start:text.index("\n        }", start)]
    start = text.index("fn yield_defers_until_park_inner(")
    end = text.index("\n    }\n", start) + len("\n    }")
    attempt = text[start:end]
    after = "            let success = fail_test_recv.await.is_err();"
    require(attempt.count(after) == 1, "unexpected stop condition")
    # Once failure is known, do not drop the runtime immediately. A worker
    # spinning on the flag cannot finish if the accept branch is cancelled.
    attempt = attempt.replace(after, after + r"""
            if !success {
                let start = std::time::Instant::now();
                let at_limit = flag.load(SeqCst);
                while !flag.load(SeqCst) && start.elapsed() < std::time::Duration::from_millis(250) {
                    std::thread::sleep(std::time::Duration::from_micros(100));
                }
                let outcome = if at_limit {
                    "already"
                } else if flag.load(SeqCst) {
                    "later"
                } else {
                    // This is a censored failure, never an accept.
                    flag.store(true, SeqCst);
                    "censored"
                };
                println!("AFTER {} {}", outcome, start.elapsed().as_nanos());
            }
""")
    return """
use tokio::{net::TcpListener, runtime::Runtime, sync::oneshot};
use std::sync::Arc;
""" + builder + "\n" + attempt + """
#[test]
fn observe() {
    let coop = std::env::var("COOPERATIVE").unwrap() == "yes";
    for _ in 0..""" + str(N) + """ {
        if yield_defers_until_park_inner(coop) {
            println!("BEFORE");
        }
    }
}
"""


def build(source, root, runtime, arm, mode):
    role = "stock" if arm == "stock" else "owner"
    tree = root / arm
    stage(source, tree, runtime)
    require(sha(tree / "source" / INPUT) == SOURCE, "different rt_common")
    target = "rt_common"
    if mode == "after":
        target = "diagnostic_yield"
        folder = tree / (role + "-tests")
        (folder / "observer.rs").write_text(diagnostic(source / INPUT))
        with (folder / "Cargo.toml").open("a") as f:
            f.write('\n[[test]]\nname = "diagnostic_yield"\npath = "observer.rs"\n')
    args = ["cargo", "build", "--locked", "--test", target, "-p", f"parity-{role}-tests",
            "-p", f"parity-{role}-apps", "--message-format=json"]
    env = dict(os.environ, CARGO_INCREMENTAL="0", RUSTFLAGS="--cfg tokio_unstable",
               CARGO_TARGET_DIR=str(root / "target"))
    env.pop("CARGO_ENCODED_RUSTFLAGS", None)
    result = subprocess.run(args, env=env, cwd=tree, stdout=subprocess.PIPE, text=True, check=True)
    executables = [Path(r["executable"]) for r in map(json.loads, result.stdout.splitlines())
                   if r.get("executable") and r.get("target", {}).get("name") == target]
    [binary] = executables
    path = tree / target
    shutil.copy2(binary, path)
    return path


def plan(blocks):
    for rep, order in enumerate(list(itertools.permutations(ARMS)) * blocks):
        for name in CASES[::1 if (rep // 6) % 2 == 0 else -1]:
            for position, arm in enumerate(order):
                yield rep, position, name, arm


def observe(raw):
    outcomes = Counter()
    waits = []
    for line in raw.splitlines():
        # libtest can prefix the first print with the test name.
        line = line.removeprefix(b"test observe ... ")
        if line.strip() == b"BEFORE":
            outcomes["before"] += 1
        elif line.startswith(b"AFTER "):
            _, name, ns = line.decode().split()
            require(name in ("already", "later", "censored"), "unknown outcome")
            outcomes[name] += 1
            waits.append([name, int(ns)])
    require(outcomes.total() == N, "missing observation")
    return dict(outcomes=outcomes, waits=waits)


def run(source, baseline, runtime, root, mode, blocks):
    root.mkdir(exist_ok=False, parents=True)
    bins = {arm: build(source, root, baseline if arm == "published" else runtime, arm, mode)
            for arm in ARMS}
    hashes = {arm: sha(binary) for arm, binary in bins.items()}
    require(len(set(hashes.values())) == len(ARMS), "client identity")
    counts = Counter()
    with (root / "results.jsonl").open("x") as output:
        for i, j, name, arm in plan(blocks):
            cmd = [bins[arm], "--test-threads=1", "--color=never", "--exact"]
            cmd.extend([name] if mode == "exact" else ["observe", "--nocapture"])
            env = dict(os.environ, COOPERATIVE="yes" if name == CASES[0] else "no")
            started = monotonic()
            try:
                result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        env=env, cwd=root / arm / "source/tokio", timeout=30)
                status, raw = result.returncode, result.stdout
            except subprocess.TimeoutExpired as e:
                status, raw = "timeout", e.output or b""
            duration = monotonic() - started
            if status == 0:
                require(b"1 passed; 0 failed;" in raw, "missing case")
            else:
                (root / f"{i}-{j}-{name}.log").write_bytes(raw)
            row = dict(rep=i, position=j, arm=arm, name=name, seconds=duration, source=SOURCE,
                       binary=hashes[arm], status=status, log=sha256(raw).hexdigest())
            if mode == "after":
                require(status == 0, (name, status, raw[-500:]))
                row.update(observe(raw))
                counts.update({(name, arm, k): v for k, v in row["outcomes"].items()})
            else:
                require(("test " + name + " ... ").encode() in raw, "case did not start")
                counts[name, arm, status] += 1
            print(json.dumps(row, sort_keys=True), file=output, flush=True)
    print(sorted(counts.items()), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("exact", "after"))
    parser.add_argument("source", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--blocks", type=int, default=6)
    args = parser.parse_args()
    if args.blocks < 1:
        parser.error("need at least one block of six orders")
    run(args.source.resolve(), args.baseline.resolve(), args.runtime.resolve(),
        args.out.resolve(), args.mode, args.blocks)
