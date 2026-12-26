#!/usr/bin/env python3
"""Compare two builds of the same executor with alternating AB / BA order."""
import argparse
import csv
import itertools
import statistics
import subprocess
import sys
import bench


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("candidate")
    parser.add_argument("--cpus", type=int, nargs="+", default=[1, 4, 8])
    parser.add_argument("--repeat", type=int, default=6)
    parser.add_argument("--profiles", choices=bench.PROFILES, nargs="+",
                        default=["chain", "fanout", "yield", "inject"])
    parser.add_argument("--engines", nargs="+", choices=bench.ENGINES, default=bench.ENGINES[1:])
    args = parser.parse_args()
    if args.repeat < 2 or args.repeat % 2:
        parser.error("--repeat must be a positive even number")
    checksums, groups = {}, {}
    writer = None
    builds = [("base", args.base), ("candidate", args.candidate)]
    for trial in range(args.repeat):
        for profile, cpu, engine in itertools.product(args.profiles, args.cpus, args.engines):
            case, jobs, clients, width, rounds = bench.PROFILES[profile]
            for label, binary in (builds if trial % 2 == 0 else reversed(builds)):
                command = [binary, engine, case, cpu, jobs, clients, width, rounds]
                out = subprocess.check_output(list(map(str, command)), text=True, timeout=180)
                row, = csv.DictReader(out.splitlines())
                keys = ("engine", "case", "budget", "jobs", "clients", "width", "rounds")
                for key, expected in zip(keys, command[1:]):
                    if row[key] != str(expected):
                        raise ValueError(f"mismatched {key} in {command}")
                if int(row["owners"]) != cpu or int(row["workers"]) != cpu * (4 if engine == "unslow4" else 1):
                    raise ValueError(f"wrong pool size in {command}")
                if checksums.setdefault(profile, row["checksum"]) != row["checksum"]:
                    raise ValueError(f"checksum mismatch in {command}")
                row.setdefault("mach_calls", "")
                row.setdefault("unix_calls", "")
                row.update(build=label, trial=trial + 1, profile=profile)
                if writer is None:
                    writer = csv.DictWriter(sys.stdout, fieldnames=row.keys(), lineterminator="\n")
                    writer.writeheader()
                writer.writerow(row)
                sys.stdout.flush()
                groups.setdefault((profile, cpu, engine, label), []).append(row)

    print("profile cpu engine build ns/job Mjob/s p99_us p999_us", file=sys.stderr)
    for group, rows in groups.items():
        def median(key):
            return statistics.median(float(row[key]) for row in rows)
        print(*group, f"{median('cpu_ns_job'):.1f} {median('jobs_sec')/1e6:.3f}",
              f"{median('p99_ns')/1e3:.2f} {median('p999_ns')/1e3:.2f}", file=sys.stderr)


if __name__ == "__main__":
    main()
