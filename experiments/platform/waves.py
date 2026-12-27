"""Vary one caller's wave width with a constant total number of useful tasks."""
import argparse
import csv
from itertools import permutations, product
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bench
from bench import require

WIDTHS = (31, 32, 33, 64, 96, 127, 128, 129, 160, 255, 256, 257)
CELLS = tuple(product((4, 8), WIDTHS))
ARMS = ("tokio", "default", "half")
JOBS = 65536
CHECK = 10603811781859386395
MEASURES = ("cpu_ns_job", "jobs_sec", "p50_ns", "p99_ns", "p999_ns", "cores",
            "user_us", "sys_us", "voluntary", "involuntary", "moves", "overload_moves",
            "delay_moves", "stall_moves", "parks", "checks")


def plan():
    rand = random.Random(261255)
    order = {cell: rand.sample(list(permutations(ARMS)), 6) for cell in CELLS}
    for trial in range(6):
        for n, width in rand.sample(CELLS, len(CELLS)):
            for pos, arm in enumerate(order[n, width][trial]):
                yield trial, pos, arm, n, width


def validate(row, spec):
    trial, pos, arm, n, width = spec
    require((int(row["trial"]), int(row["position"]), row["variant"]) == (trial, pos, arm),
            "variant or order")
    mask = list(map(int, row["mask"].split(",")))
    require(len(mask) == len(set(mask)) == n and min(mask) >= 0, "CPU count")
    engine = "tokio" if arm == "tokio" else "unslow1"
    bench.validate_row(row, "inject", n, engine, JOBS,
                       profiles={"inject": ("inject", JOBS, 1, width, 32)}, checksums={"inject": CHECK})
    require(int(row["cross_edges"]) == JOBS and int(row["resume_changes"]) == 0, "caller")
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]), "switches")
    require(min(int(row[k]) for k in ("voluntary", "involuntary")) >= 0, "negative usage")
    require(int(row["host_ticks"]) > 0, "missing CPU snapshot")
    if arm != "tokio":
        require(int(row["polls"]) == JOBS, "non-suspending jobs")


def collect(path, folder):
    require(sys.platform == "linux", "Linux affinity")
    cpus = subprocess.check_output(["lscpu", "-p=CPU,CORE,SOCKET"], text=True)
    first = {}
    for row in csv.reader(cpus.splitlines()):
        if row and not row[0].startswith("#"):
            first.setdefault(tuple(row[1:]), row[0])
    require(len(first) >= 8, "need eight cores")
    with path.open("x", newline="") as f:
        for i, spec in enumerate(plan()):
            trial, pos, arm, n, width = spec
            exe = folder / ("half" if arm == "half" else "compare")
            engine = "tokio" if arm == "tokio" else "unslow1"
            mask = ",".join(list(first.values())[:n])
            cmd = ["taskset", "-c", mask, str(exe.resolve()), engine, "inject", n, JOBS, 1, width, 32]
            before = bench.host_ticks()
            raw = subprocess.check_output(list(map(str, cmd)), text=True, timeout=60)
            ticks = bench.host_delta(before, bench.host_ticks())
            r, = csv.DictReader(raw.splitlines())
            r.update(trial=trial, position=pos, variant=arm, mask=mask, **ticks)
            validate(r, spec)
            if not i:
                w = csv.DictWriter(f, fieldnames=r.keys(), lineterminator="\n")
                w.writeheader()
            w.writerow(r)
            f.flush()


def read(path):
    cells = {}
    masks = {}
    with path.open() as f:
        for r, spec in zip(csv.DictReader(f), plan(), strict=True):
            validate(r, spec)
            _, _, arm, n, width = spec
            require(masks.setdefault(n, r["mask"]) == r["mask"], "mask changed")
            cells.setdefault((n, width, arm), []).append(r)
    require(masks[8].split(",")[:4] == masks[4].split(","), "inconsistent CPU masks")
    return cells


def report(cells):
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(["budget", "width", "arm", *MEASURES, "cpu_change_pct", "rate_change_pct",
                "p99_change_pct", "p999_change_pct", "steal_windows"])
    for n, width in CELLS:
        before = cells[n, width, "default"]
        for arm in ARMS:
            rows = cells[n, width, arm]
            mids = [median(float(x[k]) for x in rows) if rows[0][k] else "" for k in MEASURES]
            ratios = [round(100*(median(float(y[k])/float(x[k]) for x, y in zip(before, rows))-1), 3)
                      for k in ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns")]
            w.writerow([n, width, arm, *mids, *ratios, sum(int(r["steal_ticks"]) > 0 for r in rows)])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    args = p.parse_args()
    if args.bin:
        collect(args.data, args.bin)
    report(read(args.data))
