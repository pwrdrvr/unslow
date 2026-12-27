"""Change stall dispatch only. Use the locked, unmodified regression matrix."""
import argparse
from collections import defaultdict
import csv
import gzip
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "regression"), str(ROOT / "scripts")]
import bench
import run
from run import require


# Preserve the original insertion order even if the lab adds cases.
SCREEN = dict(tiny=600, stalled=5, overflow=2, consecutive=8, alternating=12,
              saturated=10, recovery=120, burst=32)
LONG = dict(stalled=20, overflow=20)
LABELS = ("tokio", "base1", "new1", "base4", "new4")


def cells(long):
    return list(itertools.product(LONG, (2, 4, 8)) if long else
                itertools.product(SCREEN, (1, 2, 4, 8)))


def plan(long):
    rng = random.Random(261260 if long else 261259)
    settings = cells(long)
    repeats = 2 if long else 1
    orders = {}
    for key in settings:
        labels = rng.sample(LABELS, 5)
        seq = [[labels[(x + offset) % 5] for x in (0, 1, 4, 2, 3)] for offset in range(5)]
        balanced = seq + [list(reversed(s)) for s in seq]
        orders[key] = [order for _ in range(repeats) for order in rng.sample(balanced, 10)]
    for trial in range(repeats * 10):
        for key in rng.sample(settings, len(settings)):
            for pos, name in enumerate(orders[key][trial]):
                yield trial, pos, *key, name


def job(case, n, name, long):
    arm = "tokio" if name == "tokio" else "unslow4" if name.endswith("4") else "unslow"
    return dict(suite="backlog", case=case, workers=n, arm=arm, rounds=(LONG if long else SCREEN)[case])


def check(row, step, long):
    trial, pos, case, n, name = step
    require((row["trial"], row["position"], row["label"]) == (trial, pos, name), "order")
    require(row["mask"] == list(range(n)), "placement")
    run.check_row(row, job(case, n, name, long))
    require(0 <= row["steal_ticks"] <= row["host_ticks"] and row["host_ticks"] > 0,
            "guest ticks")
    require(row["switches"] == row["voluntary"] + row["involuntary"], "switches")
    require(row["secondary"]["total_ns"] >= row["primary"]["total_ns"] > 0, "durations")
    for which in ("primary", "secondary"):
        stamps = row[which]
        count = stamps["count"]
        early = count - stamps["over_1ms"]
        require(0 <= early <= count, "cutoff")
        for rank, k in [(500, "p50_ns"), (950, "p95_ns"), (990, "p99_ns"),
                        (999, "p999_ns"), (1000, "max_ns")]:
            require(((rank * count + 999)//1000 > early) == (stamps[k] >= 1_000_000), "rank")
    for k in ("p50_ns", "p95_ns", "p99_ns", "p999_ns", "max_ns", "over_1ms"):
        require(row["secondary"][k] >= row["primary"][k], "completion precedes start")
    require(row["user_us"] + row["sys_us"] > 0, "empty usage")
    if name == "tokio":
        require(not row.get("cumulative"), "unexpected scheduler counters")
    else:
        m = row["cumulative"]
        require(all(type(v) is int and v >= 0 for v in m.values()), "negative counters")
        producers = n if case == "saturated" else 1
        expected = row["ops"] + 2 * producers * row["rounds"]
        require(m["owners"] == n and m["polls"] == m["spawns"] == expected, "task polls")
        require(m["stall_moves"] + m["overload_moves"] + m["delay_moves"] == m["moves"],
                "transfers")
        require(m["moves"] <= m["polls"] and row["remote_polls"] <= row["ops"],
                "remote starts")


def collect(dest, folder, long):
    require(set(range(8)) <= os.sched_getaffinity(0), "need CPUs 0..7")
    binaries = [folder / k / "regression/target/release/matrix" for k in ("before", "after")]
    programs = [hashlib.sha256(p.read_bytes()).hexdigest() for p in binaries]
    require(len(set(programs)) == 2, "different builds required")
    with dest.open("x") as f:
        print(json.dumps(dict(before=programs[0], after=programs[1])), file=f)
        for step in plan(long):
            trial, pos, case, n, name = step
            program = binaries[name.startswith("new")]
            spec = job(case, n, name, long)
            mask = list(range(n))
            cmd = ["taskset", "-c", ",".join(map(str, mask)), str(program), *map(str, spec.values())]
            start = bench.host_ticks()
            data = subprocess.check_output(cmd, text=True, timeout=45)
            delta = bench.host_delta(start, bench.host_ticks())
            row = json.loads(data)
            row.update(**delta, trial=trial, position=pos, label=name, mask=mask)
            print(json.dumps(row, separators=(",", ":")), file=f, flush=True)
            check(row, step, long)


def grouped(stream, long):
    meta = next(stream)
    require(set(meta) == {"before", "after"} and len(set(meta.values())) == 2 and
            all(len(code) == 64 and int(code, 16) > 0 for code in meta.values()), "binary ids")
    groups = defaultdict(list)
    for row, step in zip(stream, plan(long), strict=True):
        check(row, step, long)
        groups[step[2:]].append(row)
    return groups


def values(r):
    n, first, last = r["ops"], r["primary"], r["secondary"]
    row = dict(cpu_ns=1e3*(r["user_us"]+r["sys_us"])/n, wall_ns=r["wall_ns"]/n,
               avg_start_us=first["total_ns"]/n/1e3, avg_body_ns=(last["total_ns"]-first["total_ns"])/n,
               waiting=first["total_ns"]/r["wall_ns"], late=first["over_1ms"],
               p50_us=first["p50_ns"]/1e3, p99_us=first["p99_ns"]/1e3,
               p999_us=first["p999_ns"]/1e3, max_us=first["max_ns"]/1e3,
               done_p99_us=last["p99_ns"]/1e3, done_p999_us=last["p999_ns"]/1e3,
               pre=r["pre_stall"], rescued=r["rescued"], remote=r["remote_polls"],
               switches=r["switches"], user_us=r["user_us"], sys_us=r["sys_us"])
    for k in ("checks", "moves", "overload_moves", "stall_moves", "delay_moves"):
        row[k] = r.get("cumulative", {}).get(k)
    return row


def report(groups, long):
    for case, n in cells(long):
        for label in LABELS:
            samples = groups[case, n, label]
            new = [values(r) for r in samples]
            base = [values(r) for r in groups[case, n, "base"+label[-1]]] if label.startswith("new") else None
            row = dict(case=case, owners=n, label=label, ops=samples[0]["ops"],
                       steal_ticks=sum(r["steal_ticks"] for r in samples))
            for key in new[0]:
                v = [x[key] for x in new]
                row[key] = round(median(v), 4) if None not in v else ""
            for key in ("cpu_ns", "wall_ns", "avg_start_us", "p99_us", "p999_us"):
                ratios = [100*(x[key]/y[key]-1) for x, y in zip(new, base, strict=True)] if base else []
                row[key+"_change"] = round(median(ratios), 3) if ratios else ""
                row[key+"_lower"] = sum(v < 0 for v in ratios) if ratios else ""
            yield row


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    p.add_argument("--long", action="store_true", help="20 blocks, 20 waves, stalls only")
    opts = p.parse_args()
    if opts.bin:
        require(opts.data.suffix != ".gz", "collect to plain JSONL")
        collect(opts.data, opts.bin, opts.long)
    with (gzip.open if opts.data.suffix == ".gz" else open)(opts.data, "rt") as f:
        rows = list(report(grouped(map(json.loads, f), opts.long), opts.long))
    w = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
