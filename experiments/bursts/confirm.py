#!/usr/bin/env python3
"""Check the targeted cooldown change with unmodified comparison binaries."""
import argparse
from collections import defaultdict
import csv
from itertools import product
from pathlib import Path
from statistics import median
import subprocess

import lease
import run

CASES = ("chain", "inject", "tiny32", "tiny128", "medium128", "heavy32",
         "heavy49", "heavy128", "medium256", "skew")
POOLS = ("unslow1", "unslow4")


def schedule():
    for trial, case, pool in product(range(1, lease.ROUNDS + 1), CASES, POOLS):
        for position, arm in enumerate(lease.ARMS if trial % 2 else lease.ARMS[::-1], 1):
            yield dict(trial=trial, profile=case, engine=pool, position=position, arm=arm)


def validate(row, item):
    for key, value in item.items():
        run.bench.require(str(row[key]) == str(value), "unexpected block")
    name = item["profile"]
    run.bench.validate_row(row, name, 8, item["engine"], run.PROFILES[name][1],
                           profiles=run.PROFILES, checksums=run.CHECKS)


def collect(output, folder):
    with output.open("x", newline="") as f:
        writer = None
        for item in schedule():
            binary = folder / item["arm"] / "target/release/examples/compare"
            name, jobs, clients, width, rounds = run.PROFILES[item["profile"]]
            args = [binary, item["engine"], name, 8, jobs, clients, width, rounds]
            start = run.bench.host_ticks()
            stdout = subprocess.check_output(list(map(str, args)), text=True, timeout=20)
            row, = csv.DictReader(stdout.splitlines())
            row = {**item, **row, **run.bench.host_delta(start, run.bench.host_ticks())}
            validate(row, item)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def summary(path):
    groups = defaultdict(lambda: defaultdict(list))
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    expected = list(schedule())
    run.bench.require(len(rows) == len(expected), "incomplete series")
    for item, row in zip(expected, rows):
        validate(row, item)
        groups[row["profile"], row["engine"]][row["arm"]].append(row)
    print("case engine CPU_ns/job Kjobs/s p99_us p999_us switches moves")
    for key, group in groups.items():
        values = []
        for field, unit in (("cpu_ns_job", 1), ("jobs_sec", 1e3), ("p99_ns", 1e3),
                            ("p999_ns", 1e3), ("switches", 1), ("moves", 1)):
            values.append("/".join(f"{median(float(r[field]) for r in group[arm])/unit:.1f}"
                                   for arm in lease.ARMS))
        print(*key, *values)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    parser.add_argument("--builds", type=Path, help="directory created by lease.py")
    args = parser.parse_args()
    if args.out:
        if args.builds is None:
            parser.error("--out needs --builds")
        collect(args.out, args.builds)
    summary(args.out or args.summary)
