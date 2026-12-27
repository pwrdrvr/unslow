"""Vary sampling interval and overload threshold in the fixed 128-child wave."""
import argparse
import csv
from itertools import product
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bench
from bench import require

CASES = list(product((4, 8), ("unslow1", "unslow4")))
ARMS = list(product((32, 64), (100, 250, 500)))
BASELINE = 32, 250
_, JOBS, CLIENTS, WIDTH, ROUNDS = bench.PROFILES["inject"]
WAVES, TAIL = divmod(JOBS, WIDTH)
METRICS = ["cpu_ns_job", "jobs_sec", "wave_us", "p50_ns", "p99_ns", "p999_ns",
           "cores", "user_us", "sys_us", "voluntary", "involuntary", "checks", "parks",
           "moves", "overload_moves", "delay_moves", "stall_moves", "batches", "residual"]


def plan():
    # Williams design for six treatments. Balance position and immediate predecessor.
    rng = random.Random(261256)
    labels = {cell: rng.sample(ARMS, 6) for cell in CASES}
    orders = {cell: rng.sample(range(6), 6) for cell in CASES}
    for trial in range(6):
        for cell in rng.sample(CASES, len(CASES)):
            offset = orders[cell][trial]
            for pos, i in enumerate([0, 1, 5, 2, 4, 3]):
                yield trial, pos, *cell, *labels[cell][(offset + i) % 6]


def validate(row, spec):
    trial, pos, n, engine, depth, interval = spec
    require(not TAIL and WAVES == 1024 and (CLIENTS, WIDTH, ROUNDS) == (1, 128, 32),
            "changed fixed work")
    require(tuple(int(row[k]) for k in ("trial", "position", "threshold", "interval_us")) ==
            (trial, pos, depth, interval), "order or setting")
    bench.validate_row(row, "inject", n, engine, JOBS)
    mask = list(map(int, row["mask"].split(",")))
    require(len(set(mask)) == len(mask) == n and min(mask) >= 0, "bad affinity")
    require((int(row["cross_edges"]), int(row["resume_changes"]), int(row["polls"])) ==
            (JOBS, 0, JOBS), "wrong number of child polls or crossings")
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]) and
            min(int(row[k]) for k in ("voluntary", "involuntary")) >= 0, "bad switch total")
    require(int(row["host_ticks"]) > 0, "no CPU snapshot")


def collect(path, binary):
    cpus = subprocess.check_output(["lscpu", "-p=CPU,CORE,SOCKET"], text=True)
    first = {}
    for row in csv.reader(cpus.splitlines()):
        if row and not row[0].startswith("#"):
            first.setdefault(tuple(row[1:]), row[0])
    require(len(first) >= 8, "need eight physical cores")
    with path.open("x", newline="") as f:
        for i, spec in enumerate(plan()):
            trial, pos, n, engine, depth, interval = spec
            mask = ",".join(list(first.values())[:n])
            cmd = ["taskset", "-c", mask, binary.resolve(), engine, "inject",
                   n, JOBS, CLIENTS, WIDTH, ROUNDS]
            env = dict(os.environ, TEST_DEPTH=str(depth), TEST_INTERVAL_US=str(interval))
            start = bench.host_ticks()
            raw = subprocess.check_output(list(map(str, cmd)), env=env, text=True, timeout=60)
            ticks = bench.host_delta(start, bench.host_ticks())
            r, = csv.DictReader(raw.splitlines())
            r.update(mask=mask, trial=trial, position=pos, threshold=depth, interval_us=interval, **ticks)
            validate(r, spec)
            if not i:
                writer = csv.DictWriter(f, fieldnames=r.keys(), lineterminator="\n")
                writer.writeheader()
            writer.writerow(r)
            f.flush()


def read(path):
    groups, masks = {}, {}
    with path.open() as f:
        for row, spec in zip(csv.DictReader(f), plan(), strict=True):
            validate(row, spec)
            _, _, n, engine, depth, interval = spec
            require(masks.setdefault(n, row["mask"]) == row["mask"], "mask changed")
            row["wave_us"] = int(row["wall_ns"]) / (1000 * WAVES)
            row["residual"] = int(row["moves"]) - 16 * int(row["batches"])
            groups.setdefault((n, engine, depth, interval), []).append(row)
    require(masks[8].split(",")[:4] == masks[4].split(","), "non-nested CPU sets")
    return groups


def report(groups):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    ratios = ["cpu_ns_job", "wave_us", "p99_ns", "p999_ns"]
    writer.writerow(["budget", "engine", "threshold", "interval_us", *METRICS,
                     *(k + "_change_pct" for k in ratios), "steal_windows"])
    for cell in CASES:
        before = groups[cell + BASELINE]
        for arm in ARMS:
            rows = groups[cell + arm]
            mids = [round(median(float(r[k]) for r in rows), 4) for k in METRICS]
            changes = [round(100 * (median(float(b[k])/float(a[k])
                                          for a, b in zip(before, rows, strict=True))-1), 3)
                       for k in ratios]
            writer.writerow([*cell, *arm, *mids, *changes,
                             sum(int(r["steal_ticks"]) > 0 for r in rows)])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    args = p.parse_args()
    if args.bin:
        collect(args.data, args.bin)
    report(read(args.data))
