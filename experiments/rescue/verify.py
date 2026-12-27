"""Reproduce the comparisons from the unfiltered process records."""
import argparse
import csv
import gzip
from itertools import product
import json
from pathlib import Path
import subprocess
import sys

import trial
import repeat
from trial import ROOT, require

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "peers"))
import recovery

STAGES = ("immediate", "quiet", "reserve", "final")
STUDIES = {
    "immediate": ("screen",),
    "quiet": ("screen", "long"),
    "reserve": ("screen", "long", "repeat"),
    "final": ("screen", "long", "repeat"),
}


def timings(stage, kind, builds):
    name = stage + ("" if kind == "screen" else "-" + kind)
    with gzip.open(HERE / (name + ".jsonl.gz"), "rt") as f:
        entries = list(map(json.loads, f))
    meta, *rows = entries
    if kind == "repeat":
        groups = repeat.read(iter(entries))
        require(len(list(repeat.report(groups))) == 36, "duplicate control")
        ids = (meta["base1"], meta["new1"])
    else:
        long = kind == "long"
        groups = trial.grouped(iter(entries), long)
        require(len(list(trial.report(groups, long))) == (30 if long else 160), "summary cells")
        ids = (meta["before"], meta["after"])
    for k, digest in zip(("base", stage), ids):
        require(builds.setdefault(k, digest) == digest, "changed binaries")
    return dict(study=name, processes=len(rows), host_ticks=sum(r["host_ticks"] for r in rows),
                steal_ticks=sum(r["steal_ticks"] for r in rows),
                affected=sum(r["steal_ticks"] > 0 for r in rows))


def pairs(stage):
    with gzip.open(HERE / (stage + "-pairs.csv.gz"), "rt") as f:
        data = list(csv.DictReader(f))
    rows = list(recovery.root(data))
    require(len(rows) == 42 and len(data) == 504, "incomplete pairs")
    # The shared report uses a historical label for its candidate column.
    return [{k.removesuffix("_strict") + "_candidate" if k.endswith("_strict")
             else k: v for k, v in row.items()} for row in rows]


def singleton(stage):
    with (HERE / (stage + "-singleton.csv")).open() as f:
        order = product((1, 2, 4, 8), trial.bench.ENGINES)
        for r, (n, engine) in zip(csv.DictReader(f), order, strict=True):
            require((int(r["budget"]), r["engine"]) == (n, engine), "singleton order")
            require(int(r["workers"]) == n * (4 if engine == "unslow4" else 1), "workers")
            require((int(r["rounds"]), int(r["fuse_ms"])) == (100, 20), "work")
            ns = [int(r[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
            require(0 < ns[0] and ns == sorted(ns), "latencies")
            expected = 100 if engine == "unslow4" or (engine == "unslow1" and n > 1) else 0
            require(int(r["before_fuse"]) == expected, "different singleton outcome")


def assembly(stage):
    with (HERE / (stage + "-asm.csv")).open() as f:
        rows = list(csv.DictReader(f))
    counts = {r["symbol"]: r for r in rows}
    require(len(counts) == len(rows) > 0, "duplicate or missing symbol")
    return counts


def verify():
    builds = {}
    for stage, studies in STUDIES.items():
        for study in studies:
            print(timings(stage, study, builds))
    require(len(set(builds.values())) == 1 + len(STAGES), "unmatched comparison")
    singleton("base")
    singleton("base-final")
    base = assembly("base")
    for stage in ("reserve", "final"):
        singleton(stage)
        code = assembly(stage)
        shared = base.keys() & code.keys()
        print(stage, "shared symbols", len(shared), "equal counts",
              sum(base[k] == code[k] for k in shared))
        print(stage, "CPU changes within 5 percent",
              sum(abs(row["cpu_ns_job_pct"]) <= 5 for row in pairs(stage)), "of 42")
        subprocess.run([sys.executable, "-B", ROOT / "compat/tokio/turns.py", "check-tests",
                        "--data", HERE / (stage + "-tests.jsonl.gz")], check=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pairs", choices=("reserve", "final"))
    opts = p.parse_args()
    if opts.pairs:
        recovery.print_table(pairs(opts.pairs))
    else:
        verify()
