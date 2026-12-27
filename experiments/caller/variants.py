#!/usr/bin/env python3
"""Compare two current-thread revisions and the original Tokio control."""
import argparse
from collections import defaultdict
import csv
import itertools
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys

import run as ctl

ARMS = ("base", "arm", "stock")
GROUPS = tuple(itertools.product(("pinned", "open"), ctl.CLIENTS))
METRICS = ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns")


def plan():
    rng = random.Random(261227)
    labels = list(itertools.permutations(ARMS))
    orders = {k: rng.sample(labels, len(labels)) for k in GROUPS}
    for block in range(len(labels)):
        for place, n in rng.sample(GROUPS, len(GROUPS)):
            for pos, label in enumerate(orders[place, n][block]):
                yield dict(block=str(block), position=str(pos), arm=label, affinity=place,
                           clients=str(n), interval="default",
                           engine="tokio-ct" if label == "stock" else "unslow-ct")


def collect(path, before, after):
    ctl.require(not before.samefile(after) and before.read_bytes() != after.read_bytes(),
                "two different binaries required")
    cpu = min(os.sched_getaffinity(0))
    with path.open("x", newline="") as f:
        for i, job in enumerate(plan()):
            cmd = ctl.arguments(job, after if job["arm"] == "arm" else before, cpu)
            start = ctl.host_ticks()
            out = subprocess.run(cmd, text=True, capture_output=True, check=True, timeout=20)
            usage = ctl.host_delta(start, ctl.host_ticks())
            ctl.require(not out.stderr, "stderr")
            data = dict(ctl.decode(job, out.stdout), **usage)
            if i == 0:
                writer = csv.DictWriter(f, fieldnames=data, lineterminator="\n")
                writer.writeheader()
            writer.writerow(data)
            f.flush()


def report(rows):
    by = defaultdict(dict)
    for case, row in zip(plan(), rows, strict=True):
        ctl.validate(row, case)
        by[case["affinity"], int(case["clients"]), case["block"]][case["arm"]] = row
    for aff, n in GROUPS:
        for metric in METRICS:
            vals = [[float(by[aff, n, str(i)][k][metric]) for i in range(6)] for k in ARMS]
            changes = [100 * (b / a - 1) for a, b in zip(vals[0], vals[1])]
            wins = sum((d > 0 if metric == "jobs_sec" else d < 0) for d in changes)
            yield [aff, n, metric, *[round(statistics.median(v), 3) for v in (*vals, changes)],
                   round(min(changes), 3), round(max(changes), 3), wins]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--builds", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args()
    if args.builds:
        collect(args.data, *(p.resolve() for p in args.builds))
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow("placement clients metric base arm stock change lo hi wins".split())
    with args.data.open() as stream:
        w.writerows(report(csv.DictReader(stream)))
