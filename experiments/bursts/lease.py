#!/usr/bin/env python3
"""Vary the lease and the idle interval before timing one external parent.

Build a private diagnostic example. The original benchmark stays untouched.
"""
import argparse
from collections import defaultdict
import csv
from itertools import product
import os
from pathlib import Path
from statistics import median
import subprocess

import run

BASE = run.VERSIONS["after"]
AFTER = "8ee527d13ee0926f9bf3de7b4db46e02208e2331"
GAPS = (0, 500, 1250, 2000)
LEASES = (250, 1000, 1500)
ARMS = ("original", "fresh")
ROUNDS = 6


def substitute(source, old, new):
    run.bench.require(source.count(old) == 1, f"unknown code near {old}")
    return source.replace(old, new)


def instrument(root):
    examples = root / "examples"
    source = (examples / "compare.rs").read_text()
    work = (examples / "shared/work.rs").read_text()
    source = substitute(source, "black_box(run(s.warmup()));", """
    let gap: u64 = std::env::var("GAP_US").unwrap().parse().unwrap();
    black_box(run(s.warmup()));
    let pause = Instant::now();
    if gap != 0 { std::thread::sleep(std::time::Duration::from_micros(gap)); }
    let actual_gap = pause.elapsed().as_nanos();""")
    source = substitute(source, "let mut b = unslow::Builder::new_multi_thread();", """
            let mut b = unslow::Builder::new_multi_thread();
            let us = std::env::var("LEASE_US").unwrap().parse().unwrap();
            b.cooldown(std::time::Duration::from_micros(us));""")
    source = source.replace('include!("shared/work.rs");', 'include!("shared/lease_work.rs");')
    source = substitute(source, "struct Job {", """struct Job {
    body: (u64, u64, usize, usize, usize),""")
    source = substitute(source, "latency_ns: start.elapsed().as_nanos() as u64,", """
            body: (0, 0, 0, 0, 0),
            latency_ns: start.elapsed().as_nanos() as u64,""")
    source = substitute(source, "for (ordinal, job) in batch.into_iter().enumerate() {", """
        for (ordinal, job) in batch.into_iter().enumerate() {
            let (start, finished, parent, worker, resumed) = job.body;
            let (wave, slot) = (ordinal / s.width, ordinal % s.width);
            let joined = job.latency_ns;
            eprintln!("{actual_gap},{wave},{slot},{parent},{worker},{resumed},{start},{finished},{joined}");""")
    work = substitute(work, "(compute(i, s.rounds), thread_id())", """
                        let began = start.elapsed().as_nanos() as u64;
                        let value = compute(i, s.rounds);
                        let ended = start.elapsed().as_nanos() as u64;
                        (value, thread_id(), began, ended)""")
    work = substitute(work, "let (value, on) = child.await.unwrap();",
                      "let (value, on, began, ended) = child.await.unwrap();")
    work = substitute(work, "results.push(Job::new(start, value, u64::from(from != on), "
                      "u64::from(previous != resumed)));", """
                    let mut job = Job::new(start, value, u64::from(from != on),
                                          u64::from(previous != resumed));
                    job.body = (began, ended, from, on, resumed);
                    results.push(job);""")
    (examples / "lease.rs").write_text(source)
    (examples / "shared/lease_work.rs").write_text(work)


def build(directory):
    directory.mkdir(parents=True)
    for arm, rev in zip(ARMS, (BASE, AFTER)):
        root = directory / arm
        root.mkdir()
        archive = subprocess.check_output(
            ["git", "archive", rev, "Cargo.toml", "Cargo.lock", "README.md", "src", "examples"],
            cwd=run.ROOT)
        subprocess.run(["tar", "-x"], input=archive, cwd=root, check=True)
        instrument(root)
        subprocess.run(["cargo", "build", "--release", "--locked", "--features", "tokio",
                        "--example", "lease", "--example", "compare"], cwd=root, check=True,
                       env=dict(os.environ, CARGO_TARGET_DIR=str(root/"target")))


def plan():
    for trial, lease, gap in product(range(1, ROUNDS + 1), LEASES, GAPS):
        for position, arm in enumerate(ARMS if trial % 2 else ARMS[::-1], 1):
            yield dict(trial=trial, lease_us=lease, gap_us=gap, position=position, arm=arm)


def diagnostic(lines, detail):
    waves = defaultdict(list)
    actual = None
    for i, line in enumerate(lines):
        gap, w, slot, parent, worker, resumed, start, done, joined = map(int, line.split(","))
        run.bench.require((w, slot) == divmod(i, 128), "wrong wave or slot")
        run.bench.require(0 <= start <= done <= joined, "events out of order")
        if detail:
            detail.write(line + "\n")
        if actual is None:
            actual = gap
        run.bench.require(actual == gap, "gap changed within a process")
        waves[w].append((parent, worker, resumed, start, done, joined))
    run.bench.require(len(lines) == 4096, "missing events")
    first = waves[0]
    finals = [max(v[5] for v in wave) for wave in waves.values()]
    latest = max(range(len(finals)), key=finals.__getitem__)
    return dict(actual_gap_ns=actual, first_workers=len({v[1] for v in first}),
                first_edges=sum(v[0] != v[1] for v in first),
                first_resumed_elsewhere=sum(v[0] != v[2] for v in first),
                first_max_start=max(v[3] for v in first), first_max_end=max(v[4] for v in first),
                first_max_observed=finals[0], first_max_body=max(v[4]-v[3] for v in first),
                first_max_join_lag=max(v[5]-v[4] for v in first),
                steady_median=median(finals[1:-1]), last_max_observed=finals[-1],
                slowest_wave=latest)


def collect(output, detail):
    folder = run.ROOT / "target/bursts" / output.stem
    build(folder)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", newline="") as f:
        writer = None
        for item in plan():
            binary = folder / item["arm"] / "target/release/examples/lease"
            args = [binary, "unslow1", "fanout", 8, 4096, 1, 128, 18000]
            env = dict(os.environ, LEASE_US=str(item["lease_us"]), GAP_US=str(item["gap_us"]))
            start = run.bench.host_ticks()
            proc = subprocess.run(list(map(str, args)), env=env, text=True, capture_output=True,
                                  timeout=15, check=True)
            ticks = run.bench.host_delta(start, run.bench.host_ticks())
            row, = csv.DictReader(proc.stdout.splitlines())
            events = diagnostic(proc.stderr.splitlines(), detail)
            row = {**item, **events, **row, **ticks}
            check(row, item)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row.keys(), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def check(row, item):
    for key, value in item.items():
        run.bench.require(str(row[key]) == str(value), "unexpected block")
    run.bench.validate_row(row, "heavy128", 8, "unslow1", 4096, profiles=run.PROFILES,
                           checksums=run.CHECKS)
    start, end, observed = (int(row["first_max_" + k]) for k in ("start", "end", "observed"))
    run.bench.require(0 <= start <= end <= observed, "invalid first-window events")
    run.bench.require(1 <= int(row["first_workers"]) <= 8, "invalid worker count")
    run.bench.require(0 <= int(row["slowest_wave"]) < 32, "invalid window")


def summary(path):
    groups = defaultdict(list)
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    schedule = list(plan())
    run.bench.require(len(schedule) == len(rows), "wrong process count")
    for item, row in zip(schedule, rows):
        check(row, item)
        groups[item["lease_us"], item["gap_us"], item["arm"]].append(row)
    print("lease_us gap_us arm actual_us workers max_start_us max_end_us max_observed_us "
          "max_lag_us steady_us final_us first_slowest p99_us")
    for key, group in groups.items():
        def med(field):
            return median(int(row[field]) for row in group)
        print(*key, round(med("actual_gap_ns")/1e3), med("first_workers"),
              *(round(med("first_max_" + field)/1e3) for field in ("start", "end", "observed",
                                                                  "join_lag")),
              round(median(float(r["steady_median"]) for r in group)/1e3),
              round(med("last_max_observed")/1e3),
              sum(int(r["slowest_wave"]) == 0 for r in group), round(med("p99_ns")/1e3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    parser.add_argument("--details", type=Path, help="all 4096 events per process in plan order")
    args = parser.parse_args()
    if args.out:
        if args.details:
            with args.details.open("x") as detail:
                collect(args.out, detail)
        else:
            collect(args.out, None)
    summary(args.out or args.summary)
