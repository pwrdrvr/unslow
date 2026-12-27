#!/usr/bin/env python3
"""Validate the full six-trial study and summarize matched per-process data."""
import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
import sys

import bench


ROOT = Path(__file__).resolve().parents[1] / "evidence" / "measurements"
HOSTS = {"intel": "Intel Xeon 8488C", "amd": "AMD EPYC 9R14", "graviton": "Graviton3"}
BUDGETS = (1, 4, 8)
NAMES = {"tokio": "Tokio", "unslow1": "U1", "unslow4": "U4"}


def check(rows):
    """Expect all 378 runs in the study, including all six run orders."""
    bench.validate_matrix(rows)
    expected = len(bench.PROFILES) * len(BUDGETS) * len(bench.ENGINES) * 6
    bench.require(len(rows) == expected, "incomplete six-trial study")
    for row in rows:
        trial, position = int(row["trial"]), int(row["position"])
        bench.require(1 <= trial <= 6 and int(row["budget"]) in BUDGETS,
                      "unexpected budget or trial number")
        bench.require(int(row["jobs"]) == bench.PROFILES[row["profile"]][1],
                      "not the original fixed job count")
        bench.require(bench.engine_order(trial - 1)[position - 1] == row["engine"],
                      "wrong scheduler order")


def medians(rows):
    check(rows)
    groups = defaultdict(list)
    for row in rows:
        groups[row["profile"], int(row["budget"]), row["engine"]].append(row)
    result = {}
    for key, group in groups.items():
        def med(name):
            return median(float(r[name]) for r in group) if group[0][name] else None
        m = {name: med(name) for name in (
            "cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns", "cores", "switches", "moves",
            "overload_moves", "delay_moves", "stall_moves", "batches", "polls", "parks",
            "cross_edges", "resume_changes", "mach_calls", "unix_calls")}
        for part in ("user", "sys"):
            m[part + "_ns_job"] = med(part + "_us") * 1000 / int(group[0]["jobs"])
        for field in ("jobs_sec", "cpu_ns_job", "p99_ns", "p999_ns"):
            values = [float(r[field]) for r in group]
            m[field + "_min"], m[field + "_max"] = min(values), max(values)
        result[key] = m
    return result


def compare(rows, reference="tokio"):
    metrics = medians(rows)
    for profile in bench.PROFILES:
        for budget in BUDGETS:
            baseline = metrics[profile, budget, reference]
            for engine in bench.ENGINES:
                values = metrics[profile, budget, engine]
                ratios = {key + "_ratio": values[key] / baseline[key]
                          for key in ("jobs_sec", "cpu_ns_job", "p99_ns", "p999_ns")}
                yield dict(profile=profile, budget=budget, engine=engine,
                           reference=reference, **values, **ratios)


def classify(r):
    cpu, rate = r["cpu_ns_job_ratio"], r["jobs_sec_ratio"]
    if cpu > 1.05 or rate < 0.95 or r["p99_ns_ratio"] > 1.05 or r["p999_ns_ratio"] > 1.10:
        return "loss"
    if cpu <= 0.95 and rate >= 1.05:
        return "win"
    return "other"


def number(value):
    return "—" if value is None else f"{value:g}"


def table(rows):
    print("| Work | CPUs | Pool | CPU ns/job | System ns/job | M jobs/s | p99 µs | p99.9 µs "
          "| Switches | Moves | CPU Δ | Rate × | p99 × |")
    print("| --- | ---: | --- |" + " ---: |" * 10)
    for r in rows:
        ratios = ("— | — | —" if r["engine"] == r["reference"] else
                  f"{r['cpu_ns_job_ratio'] - 1:+.1%} | {r['jobs_sec_ratio']:.2f} | {r['p99_ns_ratio']:.2f}")
        print(f"| {r['profile']} | {r['budget']} | {NAMES[r['engine']]} "
              f"| {r['cpu_ns_job']:.1f} | {r['sys_ns_job']:.1f} | {r['jobs_sec']/1e6:.3f} "
              f"| {r['p99_ns']/1e3:.2f} | {r['p999_ns']/1e3:.2f} "
              f"| {number(r['switches'])} | {number(r['moves'])} | {ratios} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--host", choices=[*HOSTS, "m2"], help="report one host (default Linux set)")
    source.add_argument("--input", type=Path, help="an independent six-order CSV from bench.py")
    parser.add_argument("--placement", choices=("pinned", "all"))
    parser.add_argument("--reference", choices=bench.ENGINES, default="tokio")
    parser.add_argument("--csv", action="store_true", help="include trial extrema and event counters")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.input and not args.placement:
        parser.error("specify --placement all or pinned for independent data")
    if args.host == "m2" and args.placement == "pinned":
        parser.error("macOS measurements do not use CPU affinity")
    args.placement = args.placement or ("all" if args.host == "m2" else "pinned")
    hosts = HOSTS if args.host is None else {args.host: HOSTS.get(args.host, "Apple M2 Max")}
    if args.input:
        hosts = {args.input.stem: args.input.name}
    if not args.csv:
        desc = "CPU affinity" if args.placement == "pinned" else "No affinity restriction"
        print(f"# {desc}\n")
        print("Each entry is the median of six fresh processes. Each tail is a median of "
              "per-process percentiles. CPU includes user and system time. Switches and "
              "moves are counts for the full measured workload. U1 and U4 provision one "
              "and four physical workers per CPU respectively.\n")
        print(f"The last three columns compare medians to {NAMES[args.reference]}. "
              "Lower CPU and p99 are better. Higher rate is better. "
              "See [method and limits](README.md).")
    writer = None
    counts = defaultdict(Counter)
    for host, name in hosts.items():
        path = args.input or args.root / host / (args.placement + ".csv")
        with path.open(newline="") as data:
            rows = list(compare(list(csv.DictReader(data)), args.reference))
        for row in rows:
            if row["engine"] != args.reference:
                counts[row["engine"]][classify(row)] += 1
        if not args.csv:
            print(f"\n## {name}\n")
            table(rows)
        else:
            for row in rows:
                record = dict(host=host, placement=args.placement, **row)
                if writer is None:
                    writer = csv.DictWriter(sys.stdout, record.keys(), lineterminator="\n")
                    writer.writeheader()
                writer.writerow(record)
    if not args.csv:
        print("\n## Screening counts\n")
        print("A win requires at least 5% lower CPU and 5% higher throughput. "
              "A loss takes precedence if CPU rises over 5%, rate falls over 5%, "
              "p99 rises over 5% or p99.9 rises over 10%. "
              "Other includes small changes and partial improvements. "
              "These are descriptive thresholds applied to unrounded ratios.\n")
        for engine, c in counts.items():
            print(f"- {NAMES[engine]} has {c['win']} wins, {c['loss']} losses "
                  f"and {c['other']} other comparisons.")


if __name__ == "__main__":
    main()
