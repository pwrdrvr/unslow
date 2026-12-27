"""Issuing work before vs inside block_on. Every process verifies all resulting indices."""
from pathlib import Path
import argparse
import csv
import itertools
import random
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bench import host_ticks, host_delta, require

CASES = [
    (1, 10000, 10, 24),
    (4, 1, 4096, 24), (4, 8, 2048, 24), (4, 32, 1024, 24),
    (4, 128, 256, 24), (4, 129, 256, 24), (4, 1024, 64, 24),
    (4, 10000, 10, 24), (4, 10000, 10, 0), (4, 10000, 8, 1024),
    (4, 128, 128, 8192), (4, 32, 1024, 1024),
    (8, 10000, 10, 24), (8, 10000, 8, 1024), (8, 128, 256, 24),
    (8, 128, 128, 8192),
]
ARMS = tuple(itertools.product(("stock", "base", "grouped"), ("external", "inside")))
CONTRASTS = (
    ("stock-external", "stock-inside"), ("base-external", "base-inside"),
    ("base-external", "grouped-external"), ("base-inside", "grouped-inside"),
    ("stock-external", "base-external"), ("stock-external", "grouped-external"),
    ("stock-external", "base-inside"), ("stock-inside", "base-inside")
)
BOUNDARIES = CASES + [
    (4, 33, 1024, 1024), (4, 64, 512, 1024),
    (4, 127, 128, 8192), (4, 129, 128, 8192), (4, 130, 128, 8192),
    (4, 256, 64, 8192), (4, 257, 64, 8192), (4, 512, 32, 8192),
    (4, 513, 32, 8192), (4, 4096, 8, 1024), (4, 4128, 8, 1024),
    (8, 255, 64, 8192), (8, 256, 64, 8192), (8, 257, 64, 8192),
    (8, 258, 64, 8192), (8, 512, 32, 8192), (8, 513, 32, 8192),
    (8, 8192, 4, 1024), (8, 8224, 4, 1024),
]
POLICIES = {1: ("base", "grouped", "ramp"), 2: ("base", "ramp", "pairs"),
            3: ("base", "bit", "pairs", "both"), 4: ("stock", "base", "after")}
INDEX = CASES + [(4, 130, 128, 8192), (4, 513, 32, 8192),
                 (8, 256, 64, 8192), (8, 513, 32, 8192)]
PLATFORM = INDEX + [(4, 129, 128, 8192), (4, 512, 32, 8192), (8, 512, 32, 8192)]


def settings(suite):
    if suite == 4:
        return PLATFORM, 6
    if suite == 3:
        return INDEX, 8
    return BOUNDARIES if suite else CASES, 6


def plan(boundaries=False):
    rng = random.Random({0: 261227, 1: 261231, 2: 270101, 3: 270102, 4: 270103}[boundaries])
    cases, repeats = settings(boundaries)
    orders = {}
    for key in cases:
        if boundaries == 3:
            orders[key] = []
            for _ in range(2):
                ids = rng.sample(POLICIES[boundaries], 4)
                orders[key].extend([[(ids[(x+k)%4], "external") for x in (0, 1, 3, 2)]
                                    for k in rng.sample(range(4), 4)])
        elif boundaries:
            orders[key] = rng.sample(list(itertools.permutations(
                [(arm, "external") for arm in POLICIES[boundaries]])), 6)
        else:
            ids = rng.sample(ARMS, 6)
            orders[key] = [[ids[(x+k)%6] for x in (0, 1, 5, 2, 4, 3)]
                           for k in rng.sample(range(6), 6)]
    for block in range(repeats):
        for cell in rng.sample(cases, len(cases)):
            n, width, waves, rounds = cell
            for pos, (arm, mode) in enumerate(orders[cell][block]):
                yield dict(block=str(block), position=str(pos), workers=str(n), width=str(width),
                           waves=str(waves), rounds=str(rounds), engine=arm, placement=mode)


def command(row, folder):
    stock = row["engine"] == "stock"
    name = {"grouped": "external", "stock": "base"}.get(row["engine"], row["engine"])
    return [str((folder / (name+"-requests")).resolve()), "stock" if stock else "owner",
            *(row[v] for v in ("placement","workers","width","waves","rounds"))]


def validate(row, case, sums):
    require(all(row[k] == v for k,v in case.items()), "order/settings")
    n = int(row["width"]) * int(row["waves"])
    require(n == int(row["jobs"]), "work")
    rounds, check = int(row["rounds"]), int(row["checksum"])
    require(sums.setdefault((n, rounds), check) == check, "checksum")
    if not rounds:
        require(check == n*(n+1)//2, "empty control sum")
    require(int(row["wall_ns"]) > 0 and int(row["user_us"]) + int(row["sys_us"]) > 0, "usage")
    times = [int(row[k]) for k in ("p50_ns", "p99_ns", "p999_ns", "max_ns")]
    require(0 < times[0] and times == sorted(times) and times[-1] <= int(row["wall_ns"]), "latencies")
    if case["engine"] != "stock":
        require(n == int(row["spawns"]) == int(row["polls"]), "non-suspending task count")
    else:
        require(all(row[k]=="0" for k in ("spawns","polls","moves","activations","parks")), "stock")
    require(0 <= int(row["steal_ticks"]) <= int(row["host_ticks"]), "CPU interval")


def collect(data, folder, boundaries):
    sums = {}
    with data.open("x", newline="") as f:
        for i, case in enumerate(plan(boundaries)):
            args = command(case, folder)
            before = host_ticks()
            output = subprocess.check_output(args, timeout=20, text=True)
            delta = host_delta(before,host_ticks())
            raw, = csv.DictReader(output.splitlines())
            row = dict(**case, **delta, **raw)
            validate(row, case, sums)
            if not i:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def report(data, boundaries=False):
    groups = {}
    sums = {}
    with data.open() as f:
        for row, case in zip(csv.DictReader(f), plan(boundaries), strict=True):
            validate(row, case, sums)
            key = tuple(int(row[k]) for k in ("workers","width","waves","rounds"))
            arm = row["engine"]+"-"+row["placement"]
            n = int(row["jobs"])
            metrics = {"cpu_ns": 1000*(int(row["user_us"])+int(row["sys_us"]))/n,
                       "rate": n*1e9/int(row["wall_ns"])}
            for k in ("p99_ns","p999_ns","user_us","sys_us","voluntary","involuntary","parks",
                      "activations","moves","checks"):
                metrics[k] = int(row[k])
            groups.setdefault(key, {}).setdefault(arm, {})[row["block"]] = metrics
    w = csv.writer(sys.stdout,lineterminator="\n")
    w.writerow("workers width waves rounds before after metric base candidate median_pct min_pct max_pct favorable".split())
    contrasts = CONTRASTS
    if boundaries:
        contrasts = [(a+"-external", b+"-external")
                     for a, b in itertools.combinations(POLICIES[boundaries], 2)]
    cases, repeats = settings(boundaries)
    for key in cases:
        group = groups[key]
        for a,b in contrasts:
            for k in group[a]["0"]:
                old,new = [[group[arm][str(i)][k] for i in range(repeats)] for arm in (a,b)]
                change = [100*(y/x-1) for x,y in zip(old,new)] if min(old)>0 else []
                deltas = [round(fn(change),3) for fn in (statistics.median,min,max)] if change else [""]*3
                wins = sum((x < y if k=="rate" else x > y) for x,y in zip(old,new))
                w.writerow([*key,a,b,k,round(statistics.median(old),3),round(statistics.median(new),3),*deltas,wins])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--bin", type=Path, help="collect fresh data with these binaries")
    switches = parser.add_mutually_exclusive_group()
    switches.add_argument("--boundaries", action="store_const", const=1, default=0)
    switches.add_argument("--growth", dest="boundaries", action="store_const", const=2)
    switches.add_argument("--index", dest="boundaries", action="store_const", const=3)
    switches.add_argument("--platform", dest="boundaries", action="store_const", const=4)
    args = parser.parse_args()
    if args.bin:
        collect(args.data, args.bin, args.boundaries)
    report(args.data, args.boundaries)
