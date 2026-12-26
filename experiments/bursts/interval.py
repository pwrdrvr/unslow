"""Vary only the public active sampling interval for one owner and three reserves."""
import argparse
from collections import defaultdict
import csv
from itertools import permutations
import json
import os
from pathlib import Path
from statistics import median
import subprocess

import run


VERSION = "5ac68ac41cb508f8886e7cc4dbc556df8305876f"
DELAYS = (250, 500, 1000)
PROFILES = ("chain", "fanout", "yield", "inject", "echo")
RESCUES = 200


def build(root):
    root.mkdir(parents=True)
    archive = subprocess.check_output(["git", "archive", VERSION, "src", "Cargo.toml",
                                       "Cargo.lock", "examples", "README.md"], cwd=run.ROOT)
    subprocess.run(["tar", "-x"], cwd=root, input=archive, check=True)
    manifest = {"version": VERSION, "sources": {}, "binaries": {},
                "rustc": subprocess.check_output(["rustc", "-Vv"], text=True)}
    for app in ("compare", "rescue"):
        path = root / "examples" / (app + ".rs")
        code = path.read_text()
        # Use one binary for all three delays and read the setting before warmup.
        marker = ".threads_per_cpu(factor)"
        run.bench.require(code.count(marker) == 1, "unexpected builder")
        code = code.replace(marker, marker + """
                .check_interval(std::time::Duration::from_micros(
                    std::env::var("UNSLOW_SAMPLE_US").unwrap().parse().unwrap()))""")
        if app == "rescue":
            # Keep the identical synchronous parent and child, their warmup,
            # timeout, time source and result checks. Select only the U4 case.
            start = code.index("    for budget in [1, 2, 4, 8]")
            end = code.index("        for (engine, factor)", start)
            code = code[:start] + "    for budget in [1] {\n" + code[end:]
            code = code.replace('[("unslow1", 1), ("unslow4", 4)]', '[("unslow4", 4)]')
            code = code[:code.index("mod stock {")] + code[code.index("mod local {"):]
        path.write_text(code)
        manifest["sources"][app] = run.digest(path)
    env = dict(os.environ, CARGO_TARGET_DIR=str(root / "target"))
    subprocess.run(["cargo", "build", "--release", "--locked", "--features", "tokio",
                    "--example", "compare", "--example", "rescue"],
                   cwd=root, env=env, check=True)
    for app in manifest["sources"]:
        manifest["binaries"][app] = run.digest(root / "target/release/examples" / app)
    return manifest


def plan(rescue):
    for trial, order in enumerate(permutations(DELAYS), 1):
        for profile in (("rescue",) if rescue else PROFILES):
            for pos, delay in enumerate(order, 1):
                yield dict(profile=profile, trial=trial, position=pos, interval_us=delay)


def validate(row, item):
    for k, v in item.items():
        run.bench.require(row[k] == str(v), "unexpected trial or position")
    profile = item["profile"]
    if profile == "rescue":
        expected = dict(engine="unslow4", budget=1, workers=4, rounds=RESCUES, fuse_ms=20)
        for k, v in expected.items():
            run.bench.require(row[k] == str(v), "wrong blocked control")
        run.bench.require(0 <= int(row["before_fuse"]) <= int(row["different_worker"])
                          <= RESCUES, "invalid rescue count")
        times = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
        run.bench.require(times == sorted(times), "invalid rescue quantiles")
    else:
        run.bench.validate_row(row, profile, 1, "unslow4", run.bench.PROFILES[profile][1])
        run.bench.require(int(row["switches"]) == int(row["voluntary"]) +
                          int(row["involuntary"]), "invalid switch total")


def source(path, rescue):
    return path.with_name(path.stem + "-rescue.csv") if rescue else path


def collect(path, cpu):
    root = run.ROOT / "target/bursts" / path.stem
    info = path.with_suffix(".json")
    if info.exists() or path.exists() or source(path, True).exists():
        raise FileExistsError("choose a fresh output name")
    manifest = build(root)
    os.sched_setaffinity(0, {cpu})
    manifest["cpus"] = sorted(os.sched_getaffinity(0))
    path.parent.mkdir(parents=True, exist_ok=True)
    info.write_text(json.dumps(manifest, indent=2) + "\n")
    for rescue in (False, True):
        with source(path, rescue).open("x") as stream:
            writer = None
            for item in plan(rescue):
                if rescue:
                    cmd = ["rescue", RESCUES]
                else:
                    case, jobs, clients, width, rounds = run.bench.PROFILES[item["profile"]]
                    cmd = ["compare", "unslow4", case, 1, jobs, clients, width, rounds]
                cmd[0] = root / "target/release/examples" / cmd[0]
                env = dict(os.environ, UNSLOW_SAMPLE_US=str(item["interval_us"]))
                start = run.bench.host_ticks()
                data = subprocess.check_output(list(map(str, cmd)), env=env, text=True, timeout=20)
                ticks = run.bench.host_delta(start, run.bench.host_ticks())
                result, = csv.DictReader(data.splitlines())
                row = {**item, **result, **ticks}
                validate({k: str(v) for k, v in row.items()}, item)
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=row, lineterminator="\n")
                    writer.writeheader()
                writer.writerow(row)


def read(path):
    manifest = json.loads(path.with_suffix(".json").read_text())
    run.bench.require(manifest["version"] == VERSION and len(manifest["cpus"]) == 1,
                      "wrong runtime or placement")
    groups = defaultdict(list)
    for rescue in (False, True):
        with source(path, rescue).open() as stream:
            for item, row in zip(plan(rescue), csv.DictReader(stream), strict=True):
                validate(row, item)
                groups[item["profile"], item["interval_us"]].append(row)
    return groups


def report(path):
    groups = read(path)
    print("case interval_us checks switches system_us CPU_ns_job Kjobs/s p99_us before_fuse")
    for name in (*PROFILES, "rescue"):
        for delay in DELAYS:
            rows = groups[name, delay]

            def med(key, scale=1):
                if key not in rows[0]:
                    return "-"
                return round(median(float(row[key]) for row in rows) / scale, 1)

            count = sum(int(r["before_fuse"]) for r in rows) if name == "rescue" else "-"
            print(name, delay, med("checks"), med("switches"), med("sys_us"), med("cpu_ns_job"),
                  med("jobs_sec", 1000), med("p99_ns", 1000), count)
    for name in ("host_ticks", "steal_ticks"):
        print(name, sum(int(row[name] or 0) for rows in groups.values() for row in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    parser.add_argument("--cpu", type=int, default=0)
    args = parser.parse_args()
    if args.out:
        collect(args.out, args.cpu)
    report(args.out or args.summary)
