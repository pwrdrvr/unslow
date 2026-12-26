"""Replay the rotating comparison from the repository root. See README.md."""

import csv
from pathlib import Path
import runpy
import statistics
import subprocess
import sys

BUILD = Path(".build/flip")
PROFILES = runpy.run_path(str(BUILD / "repo/scripts/bench.py"))["PROFILES"]
FIELDS = ("owners", "workers", "jobs", "clients", "width", "rounds")


def collect(trials, binaries):
    results, sums = {}, {}
    with (BUILD / (binaries[-1] + ".csv")).open("w", newline="") as data:
        writer = None
        for trial in range(trials):
            for i, (name, profile) in enumerate(PROFILES.items()):
                case, jobs, clients, width, rounds = profile
                for cpu in (1, 2):
                    for engine in ("unslow1", "unslow4"):
                        factor = int(engine[-1])
                        order = (trial + i + cpu + factor) % len(binaries)
                        for variant in binaries[order:] + binaries[:order]:
                            cmd = [BUILD / variant, engine, case, cpu, jobs, clients, width, rounds]
                            output = subprocess.check_output(list(map(str, cmd)), text=True, timeout=15)
                            row, = csv.DictReader(output.splitlines())
                            expected = [cpu, cpu * factor, jobs, clients, width, rounds]
                            if [int(row[k]) for k in FIELDS] != expected:
                                raise ValueError(f"Unexpected dimensions for {cmd}")
                            if sums.setdefault(name, row["checksum"]) != row["checksum"]:
                                raise ValueError(f"Unmatched checksum for {cmd}")
                            row = dict(profile=name, trial=trial, binary=variant, **row)
                            if writer is None:
                                writer = csv.DictWriter(data, fieldnames=row.keys())
                                writer.writeheader()
                            writer.writerow(row)
                            data.flush()
                            group = results.setdefault((name, cpu, engine), {})
                            group.setdefault(variant, []).append(row)
    print(sums)
    return results


def summarize(results, binaries):
    print("Order within each metric", *binaries)
    print("profile cpu engine    CPU ns/job          Mjob/s            p99 us             switches           moves")
    fields = [
        ("cpu_ns_job", 1, 1),
        ("jobs_sec", 1e6, 3),
        ("p99_ns", 1000, 1),
        ("switches", 1, 0),
        ("moves", 1, 0),
    ]
    for (name, cpu, engine), group in results.items():
        values = []
        for key, divisor, precision in fields:
            for variant in binaries:
                med = statistics.median(float(r[key]) for r in group[variant])
                values.append(f"{med / divisor:7.{precision}f}")
        print(f"{name:8} {cpu} {engine}", *values)


if __name__ == "__main__":
    if len(sys.argv) < 4 or not set(sys.argv[2:]) <= {"base", "clock", "bank"}:
        sys.exit("Usage: python3 experiments/flip/check.py 5 base clock bank")
    builds = sys.argv[2:]
    summarize(collect(int(sys.argv[1]), builds), builds)
