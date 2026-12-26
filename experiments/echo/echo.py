#!/usr/bin/env python3
"""Rebuild a private one-worker driver experiment and validate socket results."""
import argparse
from collections import defaultdict
import csv
import hashlib
from itertools import product, zip_longest
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bench

EARLY = "232f9d02e5ddfb3759c6fbfdaac126087316d655"
CURRENT = "e4a7b40623154164742c17bdc1dacad5b040faa3"
CONFIGS = {
    "initial": (EARLY, ("base", "drain", "tokio"), (1, 4, 8, 16, 32, 64)),
    "screen": (CURRENT, ("base", "at16", "at24"), (1, 4, 8, 16, 24, 32, 48, 64)),
}


def plan(name):
    _, builds, widths = CONFIGS[name]
    for trial, affinity, clients in product(range(6), ("pin", "open"), widths):
        for position, engine in enumerate(bench.engine_order(trial), 1):
            build = builds[bench.ENGINES.index(engine)]
            yield dict(build=build, trial=trial + 1, position=position,
                       affinity=affinity, clients=clients,
                       engine="tokio" if build == "tokio" else "unslow1")


def validate(row, item):
    for k, v in item.items():
        bench.require(row[k] == str(v), f"wrong {k} at {item}")
    batch = ("echo", 16384, item["clients"], 1, 32)
    bench.validate_row(row, "echo", 1, item["engine"], 16384, profiles={"echo": batch})


def variant(patch, build):
    if build == "drain":
        return patch
    n = int(build.removeprefix("at"))
    # Also make the blocked-worker test hold the full requested backlog.
    for old, new in [("IO_BATCH: usize = 8;", f"IO_BATCH: usize = {n};"),
                     ("for _ in 0..8 {", f"for _ in 0..{n} {{"),
                     ("a ninth task", "one more task"),
                     ("queued < 9 {", f"queued < {n + 1} {{"),
                     ("(1, 9));", f"(1, {n + 1}));")]:
        bench.require(patch.count(old) == 1, "unexpected patch")
        patch = patch.replace(old, new)
    return patch


def compile_variants(work, name):
    rev, builds, _ = CONFIGS[name]
    work.mkdir(parents=True)
    tree = work / "src"
    tree.mkdir()
    files = ("Cargo.toml", "Cargo.lock", "README.md", "src", "examples", "tests")
    sources = subprocess.check_output(["git", "archive", rev, *files], cwd=ROOT)
    patch = (HERE / ("v1.patch" if rev == EARLY else "v2.patch")).read_text()
    hashes = {}
    for build in builds:
        if build == "tokio":
            continue
        subprocess.run(["tar", "-x"], input=sources, cwd=tree, check=True)
        if build != "base":
            subprocess.run(["patch", "--batch", "-s", "-F0", "-p1"],
                           input=variant(patch, build), text=True, cwd=tree, check=True)
        env = dict(os.environ, CARGO_TARGET_DIR=str(work / "target"))
        subprocess.run(["cargo", "test", "--release", "--locked", "--all-features",
                        "--test", "compatibility", "--", "--test-threads=1"],
                       check=True, cwd=tree, env=env, stdout=sys.stderr)
        subprocess.run(["cargo", "build", "--locked", "--release", "--features",
                        "tokio", "--example", "compare"], check=True, cwd=tree, env=env)
        binary = work / build
        shutil.copy2(work / "target/release/examples/compare", binary)
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        bench.require(digest not in hashes.values(), "identical binaries")
        hashes[build] = digest
    return {"revision": rev, "name": name, "binaries": hashes,
            "rustc": subprocess.check_output(["rustc", "-Vv"], text=True).strip(),
            "allowed_cpus": sorted(os.sched_getaffinity(0))}


def collect(path, name):
    work = ROOT / "target/echo" / path.stem
    path.parent.mkdir(parents=True, exist_ok=True)
    info = path.with_suffix(".json")
    if path.exists() or info.exists() or work.exists():
        raise FileExistsError("use a fresh stem")
    metadata = compile_variants(work, name)
    info.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
    with path.open("x", newline="") as f:
        writer = None
        for item in plan(name):
            engine = item["engine"]
            binary = work / ("base" if engine == "tokio" else item["build"])
            command = [binary, engine, "echo", 1, 16384, item["clients"], 1, 32]
            if item["affinity"] == "pin":
                command = ["taskset", "-c", metadata["allowed_cpus"][0], *command]
            start = bench.host_ticks()
            output = subprocess.check_output(list(map(str, command)), text=True, timeout=20)
            ticks = bench.host_delta(start, bench.host_ticks())
            row, = csv.DictReader(output.splitlines())
            row.update(ticks)
            row.update({k: str(v) for k, v in item.items() if k not in row})
            validate(row, item)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def read(rows, name):
    groups = defaultdict(lambda: defaultdict(list))
    for item, row in zip_longest(plan(name), rows):
        bench.require(row is not None and item is not None, "incomplete or extra rows")
        validate(row, item)
        groups[item["affinity"], item["clients"]][item["build"]].append(row)
    return groups


def summary(path, name):
    with path.open(newline="") as f:
        groups = read(csv.DictReader(f), name)
    _, builds, _ = CONFIGS[name]
    print("# Single-worker socket measurements\n")
    print(f"[Raw processes]({path.name}) · [method and controls](README.md)\n")
    print("Each cell reads **" + " / ".join(builds) + "**. Medians use six processes. "
          "Pin uses one allowed vCPU for every thread. Open uses the original CPU mask.\n")
    print("| Mask | Clients | CPU ns/job | System ns/job | Thousand jobs/s | "
          "Switches | p99 µs | p99.9 µs |")
    print("| --- |" + " ---: |" * 7)
    for (mask, n), samples in groups.items():
        cells = []
        for field, scale, places in [("cpu_ns_job", 1, 0), ("sys_us", 16.384, 0),
                                     ("jobs_sec", 1e3, 1), ("switches", 1, 0),
                                     ("p99_ns", 1e3, 1), ("p999_ns", 1e3, 1)]:
            values = [median(float(r[field]) for r in samples[v])/scale for v in builds]
            cells.append(" / ".join(f"{x:.{places}f}" for x in values))
        print(f"| {mask} | {n} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--summary", type=Path)
    cli.add_argument("name", choices=CONFIGS)
    args = cli.parse_args()
    if args.out:
        collect(args.out, args.name)
    summary(args.out or args.summary, args.name)
