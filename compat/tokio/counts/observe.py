"""Measure the reader, occasional sampling and the no-reader control during real work."""
import argparse
import csv
import itertools
import os
from pathlib import Path
import random
import re
from statistics import median
import subprocess
import sys

from matrix import digest, host, require

WORK = 131072
COLUMNS = ("n stride work reads checksum wall user_us sys_us switches voluntary "
           "involuntary p50 p99 p999 maximum moves polls").split()
FIELDS = COLUMNS + ["steal", "ticks", "block", "pos", "arm", "binary", "source"]
ARMS = ("before", "after")
SOURCE = Path(__file__).with_name("observer.rs")


def plan():
    rng = random.Random(261299)
    cells = list(itertools.product((1, 4, 8), (0, 128, 1)))
    for block in range(12):
        order = list(enumerate(cells))
        rng.shuffle(order)
        for index, (n, stride) in order:
            for pos, arm in enumerate(ARMS if (index + block) % 2 else reversed(ARMS)):
                yield n, stride, block, pos, arm


def check(row, expected):
    require(set(row) == set(FIELDS), "wrong columns")
    require(tuple(row[k] for k in ("n", "stride", "block", "pos", "arm")) == expected, "order")
    n, stride = expected[:2]
    require(row["work"] == WORK and row["checksum"] == WORK * (WORK - 1) // 2, "work or sum")
    require(row["reads"] == (WORK // stride if stride else 0), "read frequency")
    require(all(row[k] >= 0 for k in COLUMNS + ["steal", "ticks"]), "negative value")
    require(row["polls"] >= WORK + n, "missed polls")
    require(row["switches"] == row["voluntary"] + row["involuntary"], "switch count")
    require(row["ticks"] >= row["steal"], "guest accounting")
    require(row["user_us"] + row["sys_us"] > 0, "no CPU time")
    require(0 < row["p50"] <= row["p99"] <= row["p999"] <= row["maximum"] <= row["wall"],
            "latencies")


def run(folder):
    require(set(range(8)) <= os.sched_getaffinity(0), "needs CPU IDs 0 to 7")
    apps = {arm: folder / f"{arm}-observer" for arm in ARMS}
    hashes = {arm: digest(path) for arm, path in apps.items()}
    require(len(set(hashes.values())) == 2, "same binary")
    source = digest(SOURCE)
    out = csv.DictWriter(sys.stdout, FIELDS, lineterminator="\n")
    out.writeheader()
    for job in plan():
        n, stride, block, pos, arm = job
        cmd = ["taskset", "-c", f"0-{n-1}", apps[arm], str(n), str(stride)]
        start = host()
        p = subprocess.run(cmd, check=True, timeout=60, capture_output=True, text=True)
        end = host()
        require(not p.stderr, "unexpected output")
        row = dict(zip(COLUMNS, map(int, p.stdout.strip().split(",")), strict=True))
        row.update(steal=end[0] - start[0], ticks=end[1] - start[1], block=block, pos=pos,
                   arm=arm, binary=hashes[arm], source=source)
        check(row, job)
        out.writerow(row)
        sys.stdout.flush()


def load(rows):
    pairs, binaries = {}, {}
    source = digest(SOURCE)
    for raw, key in zip(rows, plan(), strict=True):
        row = {k: v if k in ("arm", "binary", "source") else int(v) for k, v in raw.items()}
        check(row, key)
        arm = row["arm"]
        require(row["source"] == source, "source mismatch")
        require(re.fullmatch("[0-9a-f]{64}", row["binary"]) and
                binaries.setdefault(arm, row["binary"]) == row["binary"], "binary drift")
        row["cpu_ns"] = (row["user_us"] + row["sys_us"]) * 1000 / WORK
        row["wall_ns"] = row["wall"] / WORK
        pairs.setdefault(key[:2], {}).setdefault(row["block"], {})[arm] = row
    require(len(set(binaries.values())) == 2, "same binary")
    return pairs


def render(pairs):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("workers stride metric before after change_pct lower higher".split())
    for (n, stride), blocks in sorted(pairs.items()):
        for k in ("cpu_ns", "wall_ns", "p50", "p99", "p999", "maximum", "user_us", "sys_us",
                  "voluntary", "involuntary", "moves", "polls"):
            x = [p["before"][k] for p in blocks.values()]
            y = [p["after"][k] for p in blocks.values()]
            values = list(zip(x, y, strict=True))
            change = round(median(100 * (j / i - 1) for i, j in values), 6) if all(x) else ""
            writer.writerow((n, stride, k, round(median(x), 6), round(median(y), 6), change,
                             sum(j < i for i, j in values), sum(j > i for i, j in values)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if args.run:
        run(args.input.resolve())
    else:
        with args.input.open() as f:
            render(load(csv.DictReader(f)))
