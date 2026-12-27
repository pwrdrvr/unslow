"""Replay two releases on the same round counts and endpoint diagnostics."""
import argparse
import csv
import itertools
from pathlib import Path
from statistics import median
import sys

import exchanges
import pairs
import peer_cases as app
from bench import require, validate_row, PROFILES

STUDIES = {"lanes": "linked", "controls": "steady"}
PROBES = ("base", "strict")
EXCHANGES = ("base", "linked", "strict")


def root(rows):
    # scripts/pair.py emits adjacent processes with AB/BA order.
    profiles = ("chain", "compute", "fanout", "yield", "inject", "echo", "skew")
    keys = list(itertools.product(profiles, (1, 4, 8), ("unslow1", "unslow4")))
    groups = {k: [] for k in keys}
    stream = iter(rows)
    for trial in range(1, 7):
        order = ("base", "candidate") if trial % 2 else ("candidate", "base")
        for key in keys:
            profile, cpu, engine = key
            pair = {}
            for label in order:
                r = next(stream, None)
                require(r is not None, "missing row")
                require((r["profile"], int(r["trial"]), r["build"]) == (profile, trial, label),
                        "incorrect order")
                validate_row(r, profile, cpu, engine, PROFILES[profile][1])
                require(int(r["switches"]) == int(r["voluntary"]) + int(r["involuntary"]),
                        "incorrect switch total")
                pair[label] = r
            groups[key].append((pair["base"], pair["candidate"]))
    require(next(stream, None) is None, "extra row")
    for key, trials in groups.items():
        summary = dict(zip(("profile", "cpu", "engine"), key))
        for field in ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns"):
            changes = [100 * (float(b[field]) / float(a[field]) - 1) for a, b in trials]
            summary[field + "_pct"] = round(median(changes), 3)
            summary[field + "_min"] = round(min(changes), 3)
            summary[field + "_max"] = round(max(changes), 3)
            summary[field + "_wins"] = sum((x > 0 if field == "jobs_sec" else x < 0)
                                           for x in changes)
        for field in ("voluntary", "involuntary", "user_us", "sys_us", "moves", "delay_moves"):
            for tag, group in zip(PROBES, zip(*trials), strict=True):
                summary[field + "_" + tag] = median(int(r[field]) for r in group)
        summary["steal_windows"] = sum(int(r["steal_ticks"]) > 0 for t in trials for r in t)
        yield summary


def print_table(table):
    rows = list(table)
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("suite", choices=[*STUDIES, "forced", "root"])
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    p.add_argument("--source", type=Path)
    p.add_argument("--paired", action="store_true")
    args = p.parse_args()
    if args.suite == "root":
        if args.bin:
            p.error("collect with scripts/pair.py")
        with args.data.open() as f:
            print_table(root(csv.DictReader(f)))
    elif args.suite == "forced":
        if args.bin:
            pairs.run(args.bin, args.data, EXCHANGES, exchanges.CELLS)
        pairs.report(args.data, EXCHANGES, exchanges.CELLS)
    else:
        suite = STUDIES[args.suite]
        if args.bin:
            if not args.source:
                p.error("supply --source")
            app.collect(args.data, suite, args.bin, args.source, PROBES)
        entries = app.verify(suite, app.read(args.data), PROBES)
        print_table((app.matched if args.paired else app.summarize)(entries))
