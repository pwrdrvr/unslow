"""Replay or collect unforced load snapshots on the unchanged 32-client loop."""
import argparse
from collections import defaultdict
import csv
import gzip
from itertools import permutations, product
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bench

require = bench.require
CASES = tuple(product(("chain", "compute", "yield"), (4, 8), ("unslow1", "unslow4")))
ORDERS = tuple(permutations((0, 1, 2)))
THRESHOLDS = tuple(permutations((50, 500, 20_000)))
STUDIES = ("threshold", "idle", "directed", "sampled", "multiple", "long")
SCALED_CHECKSUMS = {
    "chain": 5122203427635897006, "compute": 4216253941048467123,
    "yield": 11465096279912730501,
}


def plan(study):
    require(study in STUDIES, "unknown study")
    if study == "threshold":
        for block in range(18):
            for offset in range(len(CASES)):
                ix = (offset + block * 5) % len(CASES)
                order = THRESHOLDS[(block + ix) % 6]
                for pos, variant in enumerate(order):
                    yield [block, pos, *CASES[ix], variant]
        return
    rng = random.Random(261298)
    grid = [c for c in CASES if study != "long" or c[2] == "unslow1"]
    for block in range(18 if study == "long" else 36):
        rng.shuffle(grid)
        for case in grid:
            if study in ("idle", "directed"):
                order = (block % 2, 1 - block % 2)
            else:
                order = ORDERS[(block + CASES.index(case)) % 6]
            for pos, variant in enumerate(order):
                yield [block, pos, *case, variant]


def jobs_for(study, profile):
    return bench.PROFILES[profile][1] * (8 if study == "long" else 1)


def check(study, step, data):
    _, _, profile, n, engine, variant = step
    require(data["step"] == step, "trial or order mismatch")
    require(data["mask"] == f"0-{n-1}", "CPU mask mismatch")
    row = data["row"]
    jobs = jobs_for(study, profile)
    bench.validate_row(row, profile, n, engine, jobs)
    if study == "long":
        require(int(row["checksum"]) == SCALED_CHECKSUMS[profile], "wrong long checksum")
    require(int(row["host_ticks"]) > 0, "missing CPU counters")
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
            "invalid process switch count")
    require(min(int(row[k]) for k in ("handoffs", "batches", "checks", "parks")) >= 0,
            "negative activity counter")
    require(0 <= int(row["cross_edges"]) <= (0 if profile == "yield" else 2 * jobs),
            "invalid cross-thread edges")
    require(0 <= int(row["resume_changes"]) <= (1 if profile == "yield" else 2) * jobs,
            "invalid changes of thread")
    counts = data["workers"]
    require(len(counts) == int(row["workers"]), "missing worker")
    require(all(len(c) == 3 and all(type(x) is int and x >= 0 for x in c)
                for c in counts), "bad worker counters")
    require(sum(c[0] for c in counts) == int(row["polls"]), "poll total mismatch")
    if study == "threshold":
        require("recovered" not in data, "unexpected return counter")
    else:
        r = data["recovered"]
        require(type(r) is int and 0 <= r <= int(row["overload_moves"]), "recovered subset")
        require(variant != 0 or r == 0, "disabled policy moved tasks")


def measure(study, binary, output):
    with output.open("x") as stream:
        for step in plan(study):
            _, _, profile, n, engine, variant = step
            case, _, clients, width, rounds = bench.PROFILES[profile]
            mask = f"0-{n-1}"
            cmd = ["taskset", "-c", mask, str(binary), engine, case, str(n),
                   str(jobs_for(study, profile)), str(clients), str(width), str(rounds)]
            env = dict(os.environ)
            for key in ("STALL_US", "DISABLE", "IDLE"):
                env.pop("UNSLOW_TEST_" + key, None)
            if study == "threshold":
                env["UNSLOW_TEST_STALL_US"] = str(variant)
            elif variant == 0:
                env["UNSLOW_TEST_DISABLE"] = "1"
            elif variant == 2:
                env["UNSLOW_TEST_IDLE"] = "1"
            before = bench.host_ticks()
            proc = subprocess.run(cmd, env=env, capture_output=True, timeout=40,
                                  text=True, check=True)
            after = bench.host_ticks()
            row, = csv.DictReader(proc.stdout.splitlines())
            row.update(bench.host_delta(before, after))
            data = dict(step=step, row=row, mask=mask)
            if study == "threshold":
                data["workers"] = json.loads(proc.stderr)
            else:
                data["workers"], data["recovered"] = json.loads(proc.stderr)
            print(json.dumps(data, separators=(",", ":")), file=stream, flush=True)
            check(study, step, data)


def collect(study, records):
    checksums = {}
    groups = defaultdict(list)
    for record, step in zip(records, plan(study), strict=True):
        check(study, step, record)
        checksum = int(record["row"]["checksum"])
        require(checksums.setdefault(step[2], checksum) == checksum, "inconsistent checksum")
        groups[tuple(step[2:])].append(record)
    return groups


def load(study, path=None):
    path = path or HERE / (study + ".jsonl.gz")
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as stream:
        return collect(study, map(json.loads, stream))


def polls(d):
    # The scheduler assigns physical worker i to lane i % owners.
    n = d["step"][3]
    return [sum(w[0] for w in d["workers"][i::n]) for i in range(n)]


def peak(d):
    weights = polls(d)
    return len(weights) * max(weights) / sum(weights)


def totals(rows):
    return dict(
        launches=len(rows),
        stalled=sum(int(d["row"]["stall_moves"]) > 0 for d in rows),
        recovered=sum(d.get("recovered", 0) > 0 for d in rows),
        above_125=sum(peak(d) > 1.25 for d in rows),
        above_150=sum(peak(d) > 1.50 for d in rows),
        above_200=sum(peak(d) > 2.00 for d in rows),
        worst_peak=round(max(map(peak, rows)), 4),
        steal_ticks=sum(int(d["row"]["steal_ticks"]) for d in rows),
        host_ticks=sum(int(d["row"]["host_ticks"]) for d in rows),
    )


def differences(baseline, candidate):
    pairs = list(zip(baseline, candidate, strict=True))
    require(all(a["step"][0] == b["step"][0] for a, b in pairs), "misaligned blocks")
    out = {}
    for key in ("wall_ns", "cpu_ns_job", "p99_ns", "p999_ns", "switches"):
        x = [float(d["row"][key]) for d in baseline]
        y = [float(d["row"][key]) for d in candidate]
        require(min(x) > 0, f"zero baseline {key}")
        out["median_" + key] = round(median(q / p for p, q in zip(x, y, strict=True)), 5)
        if key in ("wall_ns", "cpu_ns_job"):
            out["sum_" + key] = round(sum(y) / sum(x), 5)
    return out


def report(study, groups):
    for key in sorted(groups):
        base = 500 if study == "threshold" else 0
        yield dict(study=study, profile=key[0], owners=key[1], engine=key[2], variant=key[3],
                   **totals(groups[key]), **differences(groups[(*key[:3], base)], groups[key]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", choices=STUDIES)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    if args.data and not args.study:
        parser.error("--data requires --study")
    if args.binary:
        if not args.data or args.data.suffix == ".gz":
            parser.error("provide a new uncompressed --data path")
        measure(args.study, args.binary.resolve(), args.data)
    studies = [args.study] if args.study else STUDIES
    rows = [r for study in studies for r in report(study, load(study, args.data))]
    out = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    out.writeheader()
    out.writerows(rows)


if __name__ == "__main__":
    main()
