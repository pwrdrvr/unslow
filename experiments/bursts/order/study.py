"""Pinned whole-process comparisons for the transfer-order experiments."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import permutations, product
from pathlib import Path
from statistics import median
import argparse
import csv
import gzip
import io
import random
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import bench

ORDINARY = (65536, 1024, 10643188468226410664)
SMALL = (65536, 16, 926949699110574399)
HEAVY = (4096, 18000, 3843184646870007444)
FIELDS = ("cpu_ns_job", "wall_ns", "jobs_sec", "p50_ns", "p99_ns", "p999_ns", "max_ns",
          "user_us", "sys_us", "switches", "polls", "moves", "batches", "stall_moves")


@dataclass(frozen=True)
class Run:
    seed: int
    cycles: int
    arms: tuple
    ordered: tuple
    controls: tuple
    spares: tuple

    def cases(self):
        if not self.ordered:
            yield "skew", 512, ORDINARY
            for width in (128, 256, 513, 768, 1024):
                yield f"medium{width}", width, ORDINARY
            yield "tiny512", 512, SMALL
            yield "heavy512", 512, HEAVY
        else:
            for label in ("compare", "reverse", "scramble"):
                for width in self.ordered if label == "compare" else self.controls:
                    yield f"{label}{width}", width, ORDINARY

    def plan(self):
        if len(self.arms) == 3:
            orders = tuple(permutations(self.arms))
        else:
            # Four-period balanced Latin square. Each adjacent ordered pair
            # occurs exactly once in the four rows.
            orders = [tuple(self.arms[(j + k) % 4] for j in (0, 1, 3, 2)) for k in range(4)]
        cells = list(product([k for k, _, _ in self.cases()], (4, 8), ("unslow1",)))
        cells.extend(product(self.spares, (4, 8), ("unslow4",)))
        rng = random.Random(self.seed)
        for trial in range(self.cycles):
            grid = cells.copy()
            rng.shuffle(grid)
            for cell in grid:
                order = orders[(trial + cells.index(cell)) % len(orders)]
                for pos, arm in enumerate(order):
                    yield trial, pos, *cell, arm


RUNS = {
    "position": Run(261316, 12, ("base", "first", "tail"), (), (), ("skew",)),
    "limit": Run(261317, 12, ("base", "tail", "bounded"),
                 (127, 128, 129, 255, 256, 257, 511, 512, 513, 768, 1024),
                 (128, 256, 512, 513), ("compare128", "compare512", "compare513")),
    "direction": Run(261319, 12, ("base", "bounded", "lifo", "octet"),
                     (128, 129, 256, 511, 512, 513, 768, 1024),
                     (128, 512), ("compare128", "compare512")),
    "waiter": Run(261320, 8, ("base", "lifo", "head", "parent"),
                  (128, 256, 512, 513), (128, 512), ("compare128", "compare512")),
    "size": Run(261322, 8, ("base", "head", "weight", "combo"),
                (255, 256, 257, 384, 511, 512, 513, 640, 768, 1024),
                (512,), ("compare256", "compare512")),
}
PROFILES = {k: ("fanout", jobs, 1, w, cost) for r in RUNS.values()
            for k, w, (jobs, cost, _) in r.cases()}
CHECKS = {k: checksum for r in RUNS.values() for k, _, (_, _, checksum) in r.cases()}


def executable(key):
    for alt in ("reverse", "scramble"):
        if key.startswith(alt):
            return alt
    return "compare"


def validate(step, row):
    t, pos, key, n, engine, arm = step
    bench.require((int(row["t"]), int(row["pos"]), row["profile"], row["arm"]) ==
                  (t, pos, key, arm), "unexpected trial, position, profile or variant")
    bench.validate_row(row, key, n, engine, PROFILES[key][1], profiles=PROFILES, checksums=CHECKS)
    bench.require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
                  "context switch accounting")
    bench.require(int(row["host_ticks"]) > 0, "missing guest ticks")
    bench.require(0 <= int(row["max_ns"]) <= int(row["wall_ns"]), "latency outside clock")
    bench.require(int(row["moves"]) <= int(row["polls"]), "moves exceed polls")


def collect(run, root):
    with (root / "measurements.csv").open("x") as stream:
        writer = None
        for step in run.plan():
            t, pos, key, n, engine, arm = step
            tool = root / arm / "target/release/examples" / executable(key)
            case, *values = PROFILES[key]
            cmd = ["taskset", "-c", f"0-{n-1}", str(tool), engine, case, str(n), *map(str, values)]
            start = bench.host_ticks()
            output = subprocess.check_output(cmd, text=True, timeout=45)
            delta = bench.host_delta(start, bench.host_ticks())
            row, = csv.DictReader(output.splitlines())
            row.update(delta, t=t, pos=pos, profile=key, arm=arm)
            if writer is None:
                writer = csv.DictWriter(stream, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            stream.flush()
            validate(step, row)


def group(run, rows):
    groups = defaultdict(lambda: defaultdict(list))
    for step, row in zip(run.plan(), rows, strict=True):
        validate(step, row)
        groups[step[2:5]][step[-1]].append(row)
    return groups


def load(name, directory=HERE / "data"):
    path = directory / f"{name}.csv.gz"
    with gzip.open(path, "rt") as f:
        return group(RUNS[name], csv.DictReader(f))


def delta(before, after, field):
    pairs = [(float(a[field]), float(b[field])) for a, b in zip(before, after, strict=True)]
    if any(a == 0 for a, _ in pairs):
        return ""
    return f"{100 * (median(b / a for a, b in pairs) - 1):.3f}"


def summary(name, groups):
    for (profile, n, engine), arms in sorted(groups.items()):
        before = arms["base"]
        for arm in RUNS[name].arms[1:]:
            after = arms[arm]
            result = dict(series=name, profile=profile, owners=n, engine=engine,
                          arm=arm, pairs=len(before))
            for key in FIELDS:
                result[key + "_pct"] = delta(before, after, key)
            for key in ("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns"):
                result[key + "_lower"] = sum(float(b[key]) < float(a[key])
                                             for a, b in zip(before, after, strict=True))
            result["cpu_and_wall_lower"] = sum(
                float(b["cpu_ns_job"]) < float(a["cpu_ns_job"]) and int(b["wall_ns"]) < int(a["wall_ns"])
                for a, b in zip(before, after, strict=True))
            result["steal_windows"] = sum(int(r["steal_ticks"]) > 0 for r in before + after)
            yield result


def derived():
    stream = io.StringIO()
    writer = None
    for name in RUNS:
        for row in summary(name, load(name)):
            if not writer:
                writer = csv.DictWriter(stream, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
    return stream.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", choices=RUNS)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.run:
        if not args.root or args.check:
            parser.error("use --run NAME --root DIR for new measurements")
        collect(RUNS[args.run], args.root)
    elif args.check:
        bench.require((HERE / "summary.csv").read_text() == derived(), "summary mismatch")
        print("Matched the complete plan, every row and all summary values.")
    else:
        sys.stdout.write(derived())
