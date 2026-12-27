"""Repeat the variable four-owner, 10,000-child tail with a duplicate baseline."""
import argparse
import csv
import gzip
import hashlib
from itertools import permutations
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

import trial
from trial import bench, require

LABELS = ("base1", "new1", "repeat")
KEYS = ("cpu_ns", "wall_ns", "avg_start_us", "p50_us", "p99_us", "p999_us",
        "late", "max_us", "overload_moves", "stall_moves", "pre", "switches")


def plan():
    rng = random.Random(261261)
    orders = list(permutations(LABELS))
    for batch in range(6):
        for index, order in enumerate(rng.sample(orders, len(orders))):
            for pos, name in enumerate(order):
                yield batch * 6 + index, pos, "overflow", 4, name


def collect(path, folder):
    require(set(range(4)) <= os.sched_getaffinity(0), "need CPUs 0..3")
    base, after = [folder / k / "regression/target/release/matrix" for k in ("before", "after")]
    programs = dict(base1=base, new1=after, repeat=base)
    with path.open("x") as f:
        print(json.dumps({k: hashlib.sha256(v.read_bytes()).hexdigest()
                          for k, v in programs.items()}), file=f)
        for step in plan():
            block, pos, case, n, name = step
            cmd = ["taskset", "-c", "0-3", str(programs[name]),
                   *map(str, trial.job(case, n, name, True).values())]
            start = bench.host_ticks()
            source = subprocess.check_output(cmd, text=True, timeout=45)
            delta = bench.host_delta(start, bench.host_ticks())
            row = json.loads(source)
            row.update(**delta, trial=block, position=pos, label=name, mask=list(range(n)))
            print(json.dumps(row, separators=(",", ":")), file=f, flush=True)
            trial.check(row, step, True)


def read(stream):
    ids = next(stream)
    require(set(ids) == set(LABELS) and ids["base1"] == ids["repeat"] != ids["new1"],
            "wrong binary assignments")
    require(all(len(s) == 64 and int(s, 16) > 0 for s in ids.values()), "binary ids")
    rows = {k: [] for k in LABELS}
    for row, step in zip(stream, plan(), strict=True):
        trial.check(row, step, True)
        rows[row["label"]].append(row)
    return rows


def report(rows):
    for ref, change in (("base1", "repeat"), ("base1", "new1"), ("repeat", "new1")):
        before = list(map(trial.values, rows[ref]))
        after = list(map(trial.values, rows[change]))
        for field in KEYS:
            b = [r[field] for r in before]
            a = [r[field] for r in after]
            pct = [100 * (y/x - 1) for x, y in zip(b, a, strict=True) if x]
            yield dict(reference=ref, comparison=change, metric=field,
                       before=round(median(b), 4), after=round(median(a), 4),
                       paired_pct=round(median(pct), 3) if len(pct) == len(b) else "",
                       lower=sum(y < x for x, y in zip(b, a, strict=True)), pairs=len(b))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    opts = p.parse_args()
    if opts.bin:
        require(opts.data.suffix != ".gz", "collect to plain JSONL")
        collect(opts.data, opts.bin)
    with (gzip.open if opts.data.suffix == ".gz" else open)(opts.data, "rt") as f:
        records = read(map(json.loads, f))
    rows = list(report(records))
    output = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    output.writeheader()
    output.writerows(rows)
