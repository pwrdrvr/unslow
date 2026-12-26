#!/usr/bin/env python3
"""Run the same release binary in fresh processes, rotating scheduler order."""
import argparse
import csv
from pathlib import Path
import statistics
import subprocess
import sys

# Profile = case, logical jobs, clients, window, arithmetic rounds per job.
PROFILES = {
    "chain": ("chain", 262144, 32, 1, 16),
    "compute": ("chain", 65536, 32, 1, 1024),
    "fanout": ("fanout", 262144, 32, 16, 24),
    "yield": ("yield", 524288, 32, 1, 16),
    "skew": ("fanout", 65536, 1, 512, 1024),
    "inject": ("inject", 131072, 1, 128, 32),
    "echo": ("echo", 16384, 32, 1, 32),
}
ENGINES = ["tokio", "unslow1", "unslow4"]


def summarize(rows):
    print("profile   cpu engine   ns/job   Mjob/s  p99 us p999 us   csw   edges resumes  moves")
    for profile in dict.fromkeys(r["profile"] for r in rows):
        group = [r for r in rows if r["profile"] == profile]
        for cpu in sorted(set(r["budget"] for r in group), key=int):
            for engine in ENGINES:
                selected = [r for r in group if r["engine"] == engine and r["budget"] == cpu]
                if not selected:
                    continue

                def med(field):
                    return statistics.median(float(r[field]) for r in selected)

                moves = "-" if engine == "tokio" else f"{med('moves'):.0f}"
                print(f"{profile:9} {cpu:>3} {engine:7} {med('cpu_ns_job'):7.1f} "
                      f"{med('jobs_sec') / 1e6:8.3f} {med('p99_ns') / 1e3:7.2f} "
                      f"{med('p999_ns') / 1e3:7.2f} {med('switches'):5.0f} "
                      f"{med('cross_edges'):7.0f} {med('resume_changes'):7.0f} {moves:>6}")


def collect(args):
    rows, checksums = [], {}
    writer = None
    with args.out.open("w", newline="") as output:
        for trial in range(args.repeat):
            for profile in args.profiles:
                case, jobs, clients, width, rounds = PROFILES[profile]
                jobs *= args.scale
                for cpu in args.cpus:
                    order = trial % len(ENGINES)
                    for position, engine in enumerate(ENGINES[order:] + ENGINES[:order]):
                        command = [args.binary, engine, case, cpu, jobs, clients, width, rounds]
                        result = subprocess.run(list(map(str, command)), text=True,
                                                stdout=subprocess.PIPE, check=True, timeout=180)
                        row, = csv.DictReader(result.stdout.splitlines())
                        assert row["engine"] == engine and int(row["jobs"]) == jobs
                        assert int(row["owners"]) == cpu
                        assert int(row["workers"]) == (4 * cpu if engine == "unslow4" else cpu)
                        if checksums.setdefault(profile, row["checksum"]) != row["checksum"]:
                            raise ValueError(f"unmatched checksum for {profile}, {cpu}, {engine}")
                        row = {"profile": profile, "trial": trial + 1, "position": position + 1, **row}
                        if not writer:
                            writer = csv.DictWriter(output, fieldnames=row.keys(), lineterminator="\n")
                            writer.writeheader()
                        writer.writerow(row)
                        output.flush()
                        rows.append(row)
            print(f"trial {trial + 1}/{args.repeat} complete", file=sys.stderr)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="target/release/examples/compare")
    parser.add_argument("--profiles", nargs="+", default=list(PROFILES), choices=PROFILES)
    parser.add_argument("--cpus", type=int, nargs="+", default=[1, 4, 8])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--scale", type=int, default=1)
    parser.add_argument("--out", type=Path, default=Path("results.csv"))
    parser.add_argument("--summary", type=Path, help="summarize an existing CSV without running tests")
    args = parser.parse_args()
    if args.summary:
        with args.summary.open(newline="") as data:
            summarize(list(csv.DictReader(data)))
    else:
        if min([args.repeat, args.scale, *args.cpus]) < 1:
            parser.error("repeat, scale and cpus must be positive")
        summarize(collect(args))


if __name__ == "__main__":
    main()
