#!/usr/bin/env python3
"""Check a coordinator/owner handoff using unchanged benchmark executables."""
import argparse
from collections import defaultdict
import csv
from itertools import product, zip_longest
import json
from pathlib import Path
from statistics import median

import boundaries
import report
import run


REPETITIONS = 300


def study():
    prior = boundaries.study(True)
    variants = {"before": prior.versions["after"],
                "after": "e4a7b40623154164742c17bdc1dacad5b040faa3"}
    names = [*run.bench.PROFILES, "tiny257", "tiny513", "medium768", "heavy128",
             "heavy129", "heavy512", "heavy513", "alternate129", "pause129", "pause513"]
    return run.Study(variants, {k: prior.profiles[k] for k in names},
                     {k: prior.checksums[k] for k in names})


def plan(selected):
    triples = [row for row in run.plan(selected)
               if (row["profile"], row["budget"], row["pool"]) == ("heavy128", 8, "unslow1")]
    for block in range(REPETITIONS // run.TRIALS):
        for row in triples:
            yield {**row, "trial": row["trial"] + run.TRIALS * block}


def tails_path(path):
    return path.with_name(path.stem + "-tails.csv")


def repeat(path, selected):
    report.read(path, selected)
    directory = run.ROOT / "target/bursts" / path.stem
    manifest = json.loads(path.with_suffix(".json").read_text())
    for arm in selected.versions:
        executable = run.binary(directory, arm, "compare")
        run.bench.require(run.digest(executable) == manifest["binaries"][arm + "/compare"],
                          "benchmark binary changed")
    with tails_path(path).open("x", newline="") as f:
        writer = None
        for item in plan(selected):
            row = run.execute(directory, item, selected)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def read_tails(rows, selected):
    groups = defaultdict(list)
    for row, item in zip_longest(rows, plan(selected)):
        run.bench.require(row is not None and item is not None, "wrong repetition count")
        run.validate(row, item, selected)
        groups[item["arm"]].append(row)
    return groups


def pinned(path):
    """Recheck the separate AB / BA control runs from scripts/pair.py."""
    groups = defaultdict(list)
    builds = ("base", "candidate")
    print("# Affinity check for the inbox change\n")
    print("Each entry reads **98ea057 / e4a7b40**. These are medians of 18 processes "
          "in each arm. [Method and results](FRESH.md).\n")
    print("| CPUs | Profile | Pool | CPU ns/job | M jobs/s | p99 µs | p99.9 µs |")
    print("| ---: | --- | --- | ---: | ---: | ---: | ---: |")
    for cpu in (1, 4, 8):
        keys = product(range(1, 19), ("chain", "fanout", "yield", "inject"),
                       ("unslow1", "unslow4"), (0, 1))
        with path.with_name(f"{path.stem}-pinned-{cpu}.csv").open(newline="") as f:
            for key, row in zip_longest(keys, csv.DictReader(f)):
                run.bench.require(key is not None and row is not None, "wrong control count")
                trial, profile, engine, order = key
                build = builds[order if trial % 2 else 1-order]
                run.bench.require((row["build"], row["profile"], int(row["trial"]))
                                  == (build, profile, trial), "wrong control order")
                run.bench.validate_row(row, profile, cpu, engine, run.bench.PROFILES[profile][1])
                groups[cpu, profile, engine, build].append(row)
        for profile, engine in product(("chain", "fanout", "yield", "inject"),
                                       ("unslow1", "unslow4")):
            cells = []
            for field, scale, digits in (("cpu_ns_job", 1, 1), ("jobs_sec", 1e6, 3),
                                         ("p99_ns", 1e3, 2), ("p999_ns", 1e3, 2)):
                values = [median(float(r[field]) for r in groups[cpu, profile, engine, arm])
                          for arm in builds]
                cells.append(" / ".join(f"{x/scale:.{digits}f}" for x in values))
            print(f"| {cpu} | {profile} | U{engine[-1]} | " + " | ".join(cells) + " |")


def summary(path, selected):
    report.report(path, selected)
    with tails_path(path).open(newline="") as f:
        groups = read_tails(csv.DictReader(f), selected)
    print("\n## Repeated costly 128 at eight workers\n")
    print(f"[All {3 * REPETITIONS} extra processes]({tails_path(path).name}). "
          "U1 and stock Tokio use eight workers. We repeat all six orders. "
          "The threshold counts use each process’s own p99. The final column "
          "also requires moves > 2 × batches. This can detect larger transfers "
          "but cannot identify which window or transfer caused a wait.\n")
    print("| Arm | Runs | CPU ns/job | Thousands of jobs/s | Median p99 µs | "
          "Median p99.9 µs | p99 > 1 ms | Also excess moves |")
    print("| --- |" + " ---: |" * 7)
    for arm in run.ARMS:
        rows = groups[arm]
        def med(key):
            return median(float(r[key]) for r in rows)
        slow = [r for r in rows if int(r["p99_ns"]) > 1_000_000]
        excess = (sum(int(r["moves"]) > 2 * int(r["batches"]) for r in slow)
                  if arm != "tokio" else "—")
        print(f"| {arm} | {len(rows)} | {med('cpu_ns_job'):.0f} | {med('jobs_sec')/1e3:.1f} | "
              f"{med('p99_ns')/1e3:.1f} | {med('p999_ns')/1e3:.1f} | {len(slow)} | {excess} |")
    p99 = {k: [int(r["p99_ns"]) for r in groups[k]] for k in run.ARMS}
    print("\n### Sensitivity to the cutoff\n")
    print("Count of processes whose own p99 was strictly above the given cutoff.\n")
    print("| Cutoff µs | Before | After | Tokio |")
    print("| ---: | ---: | ---: | ---: |")
    for cutoff in (450, 500, 1000, 1500, 2000):
        cells = [str(sum(t > cutoff * 1000 for t in p99[k])) for k in run.ARMS]
        print(f"| {cutoff} | " + " | ".join(cells) + " |")
    pairs = list(zip(p99["before"], p99["after"]))
    changes = [sum((b > 1_000_000, a > 1_000_000) == pattern for b, a in pairs)
               for pattern in ((True, False), (False, True), (True, True), (False, False))]
    print("\nAt 1 ms the threshold was exceeded in {} triples only before, {} only "
          "after, {} in both and {} in neither Unslow run.".format(*changes))
    for k in ("before", "tokio"):
        wins = sum(a < b for a, b in zip(p99["after"], p99[k]))
        opponent = "the prior release" if k == "before" else "Tokio"
        print(f"The later release had lower p99 than {opponent} in {wins}/{REPETITIONS} triples.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="fresh build, timings and 300 triples")
    action.add_argument("--summary", type=Path, help="validate both saved series")
    action.add_argument("--trace", type=Path, help="separate strace replay")
    action.add_argument("--repeat", type=Path, help="add 300 triples after trial 6")
    action.add_argument("--pinned", type=Path, help="replay the separate affinity controls")
    parser.add_argument("--trial", type=int, choices=range(1, run.TRIALS+1),
                        help="run only this trial of the standard grid")
    args = parser.parse_args()
    selected = study()
    if args.trial and not args.out:
        parser.error("--trial needs --out")
    if args.pinned:
        pinned(args.pinned)
    elif args.trace:
        import trace
        trace.traces(args.trace, selected, {"chain", "heavy128", "tiny513", "inject"})
    else:
        if args.out:
            run.collect(args.out, selected, args.trial)
            if args.trial:
                raise SystemExit(0)
        if args.out or args.repeat:
            repeat(args.out or args.repeat, selected)
        summary(args.out or args.repeat or args.summary, selected)
