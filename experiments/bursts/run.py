#!/usr/bin/env python3
"""Replay fixed versions in all six scheduler orders, or verify a retained CSV."""
import argparse
from collections import defaultdict
import csv
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import bench  # noqa: E402

VERSIONS = {
    "before": "1309075615a233cb477b36f8fd932df78d049a30",
    "after": "8fff32ca6002b6f49781bd780ff587fbe5d8bd0c",
}
EXTRA = {
    "tiny32": ("fanout", 65536, 1, 32, 16),
    "heavy32": ("fanout", 4096, 1, 32, 18000),
    "alternate32": ("fanout", 8192, 1, 32, 18000),
    "heavy49": ("fanout", 4096, 1, 49, 18000),
    "tiny128": ("fanout", 65536, 1, 128, 16),
    "medium128": ("fanout", 65536, 1, 128, 1024),
    "heavy128": ("fanout", 4096, 1, 128, 18000),
    "medium256": ("fanout", 65536, 1, 256, 1024),
}
PROFILES = {**bench.PROFILES, **EXTRA}
CHECKS = dict(bench.CHECKSUMS)
for key, (_, _, _, _, rounds) in EXTRA.items():
    CHECKS[key] = {16: 926949699110574399, 18000: 3843184646870007444,
                   1024: 10643188468226410664}[rounds]
CHECKS["alternate32"] = 17700300711722768840
ARMS = ("before", "after", "tokio")
TRIALS = 6


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(directory):
    """Export only tracked inputs. Each version gets fresh Cargo outputs."""
    directory.mkdir(parents=True)
    manifest = dict(revisions=VERSIONS, machine=platform.machine(), system=platform.system(),
                    release=platform.release(), cpus=os.cpu_count(),
                    rustc=subprocess.check_output(["rustc", "-Vv"], text=True).strip(),
                    flags=os.environ.get("RUSTFLAGS", ""), binaries={}, inputs={})
    inputs = ["Cargo.toml", "Cargo.lock", "src", "README.md", "examples"]
    for arm, version in VERSIONS.items():
        work = directory / arm
        work.mkdir()
        archive = subprocess.check_output(["git", "archive", version, *inputs], cwd=ROOT)
        subprocess.run(["tar", "-x"], input=archive, cwd=work, check=True)
        harness = [work / x for x in ("Cargo.toml", "Cargo.lock", "examples/compare.rs",
                   "examples/shared/usage.rs", "examples/shared/work.rs")]
        for path in harness:
            key = str(path.relative_to(work))
            sha = digest(path)
            bench.require(manifest["inputs"].setdefault(key, sha) == sha, f"changed harness {key}")
        # The standard controls use the original compare build. This second
        # binary changes only the arithmetic length on even indices, including
        # the out-of-window result oracle. No scheduler-specific branching.
        source = (work / "examples/compare.rs").read_text()
        marker = "fn compute(index: usize, rounds: usize) -> u64 {"
        bench.require(source.count(marker) == 1, "unknown arithmetic kernel")
        alternate = marker + "\n    let rounds = if index % 2 == 0 { 8 } else { rounds };"
        (work / "examples/alternate.rs").write_text(source.replace(marker, alternate))
        env = dict(os.environ, CARGO_TARGET_DIR=str(work / "target"))
        subprocess.run(["cargo", "build", "--locked", "--release", "--features", "tokio",
                        "--example", "compare", "--example", "alternate"],
                       check=True, cwd=work, env=env)
        for app in ("compare", "alternate"):
            manifest["binaries"][arm + "/" + app] = digest(binary(directory, arm, app))
    return manifest


def binary(directory, arm, app):
    # The Tokio engine uses the same executable as the original scheduler.
    return directory / ("before" if arm == "tokio" else arm) / "target/release/examples" / app


def settings():
    for profile in PROFILES:
        for budget in ([4, 8] if profile in EXTRA else [1, 4, 8]):
            for local in ("unslow1", "unslow4"):
                yield profile, budget, local


def plan():
    for trial in range(TRIALS):
        order = [ARMS[bench.ENGINES.index(e)] for e in bench.engine_order(trial)]
        for profile, budget, local in settings():
            for pos, arm in enumerate(order, 1):
                yield dict(profile=profile, budget=budget, pool=local, trial=trial+1, position=pos,
                           arm=arm, engine="tokio" if arm == "tokio" else local)


def validate(row, item):
    for key, expected in item.items():
        bench.require(row[key] == str(expected), f"wrong {key} at {item}")
    name = item["profile"]
    bench.validate_row(row, name, item["budget"], item["engine"], PROFILES[name][1],
                       profiles=PROFILES, checksums=CHECKS)


def collect(output):
    output.parent.mkdir(exist_ok=True, parents=True)
    directory = ROOT / "target" / "bursts" / output.stem
    info = output.with_suffix(".json")
    if output.exists() or info.exists() or directory.exists():
        raise FileExistsError("use a fresh output name and target/bursts/<stem>")
    manifest = build(directory)
    info.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    with output.open("x", newline="") as f:
        writer = None
        for item in plan():
            name = item["profile"]
            case, jobs, clients, width, rounds = PROFILES[name]
            app = "alternate" if name == "alternate32" else "compare"
            cmd = [binary(directory, item["arm"], app), item["engine"], case,
                   item["budget"], jobs, clients, width, rounds]
            start = bench.host_ticks()
            out = subprocess.check_output(list(map(str, cmd)), text=True, timeout=30)
            delta = bench.host_delta(start, bench.host_ticks())
            data, = csv.DictReader(out.splitlines())
            validate({**{k: str(v) for k, v in item.items()}, **data}, item)
            row = {**item, **data, **delta}
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def summarize(rows):
    groups = defaultdict(list)
    for item, row in itertools.zip_longest(plan(), rows):
        bench.require(item is not None and row is not None, "incomplete or extended schedule")
        validate(row, item)
        groups[row["profile"], int(row["budget"]), row["pool"], row["arm"]].append(row)
    for profile, cpu, pool in settings():
        for arm in ARMS:
            group = groups[profile, cpu, pool, arm]

            def med(key):
                return median(float(r[key]) for r in group) if group[0][key] else None

            ticks = sum(int(r["host_ticks"] or 0) for r in group)
            stolen = sum(int(r["steal_ticks"] or 0) for r in group)
            yield dict(profile=profile, budget=cpu, pool=pool, arm=arm,
                       **{k: med(k) for k in ("cpu_ns_job", "jobs_sec", "user_us", "sys_us",
                          "cores", "p99_ns", "p999_ns", "switches", "moves", "batches",
                          "stall_moves", "parks", "mach_calls", "unix_calls")},
                       steal_pct=round(100 * stolen / ticks, 3) if ticks else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="build and write a new timing CSV")
    action.add_argument("--summary", type=Path, help="verify and summarize existing CSV only")
    args = parser.parse_args()
    if args.out:
        collect(args.out)
    with (args.out or args.summary).open(newline="") as f:
        rows = list(summarize(csv.DictReader(f)))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
