"""Compare untouched release executables and an identical baseline repeat."""
import argparse
from collections import defaultdict
import csv
import gzip
from itertools import permutations, product
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

from study import bench, require, SCALED_CHECKSUMS

PROFILES = ("chain", "compute", "fanout", "yield", "inject", "echo", "skew")
ENGINES = ("unslow1", "unslow4")
PRIMARY = tuple(product(PROFILES, (1, 4, 8), ENGINES, (1,)))
REPEAT = (
    *product(("chain", "compute", "yield"), (4, 8), ("unslow1",), (1,)),
    ("inject", 8, "unslow1", 1),
    ("skew", 8, "unslow1", 1),
    ("echo", 1, "unslow1", 1),
    ("chain", 8, "unslow4", 1),
)
LONG = tuple(product(("chain",), (4, 8), ("unslow1",), (8,)))
ORDERS = tuple(permutations(("base", "candidate", "copy")))


def plan(triples):
    if not triples:
        for block in range(1, 13):
            order = ("base", "candidate")
            for case in PRIMARY:
                for label in order if block % 2 else reversed(order):
                    yield block, case, label
        return
    rng = random.Random(261311)
    for block in range(1, 37):
        grid = [*REPEAT, *(LONG if block <= 18 else ())]
        rng.shuffle(grid)
        for case in grid:
            order = ORDERS[(block + (REPEAT + LONG).index(case)) % 6]
            for label in order:
                yield block, case, label


def check(step, row):
    block, (profile, n, engine, scale), label = step
    require((int(row["trial"]), row["profile"], row["build"], int(row.get("scale", 1)))
            == (block, profile, label, scale), "wrong trial, profile, label or scale")
    jobs = bench.PROFILES[profile][1] * scale
    bench.validate_row(row, profile, n, engine, jobs)
    if scale != 1:
        require(scale == 8 and int(row["checksum"]) == SCALED_CHECKSUMS[profile],
                "scaled checksum mismatch")
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
            "invalid switches")
    require(int(row["host_ticks"]) > 0, "missing guest CPU counters")


def collect(before, after, output):
    with output.open("x") as f:
        writer = None
        for step in plan(True):
            block, (profile, n, engine, scale), label = step
            case, jobs, clients, width, rounds = bench.PROFILES[profile]
            binary = after if label == "candidate" else before
            cmd = ["taskset", "-c", f"0-{n-1}", str(binary), engine, case, str(n),
                   str(jobs * scale), str(clients), str(width), str(rounds)]
            t0 = bench.host_ticks()
            out = subprocess.check_output(cmd, text=True, timeout=60)
            delta = bench.host_delta(t0, bench.host_ticks())
            row, = csv.DictReader(out.splitlines())
            row.update(delta, build=label, profile=profile, trial=block, scale=scale)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row.keys(), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()
            check(step, row)


def replay(records, triples):
    groups = defaultdict(lambda: defaultdict(list))
    for row, step in zip(records, plan(triples), strict=True):
        check(step, row)
        _, case, label = step
        groups[case][label].append(row)
    return groups


def compare(groups):
    for case, arms in sorted(groups.items()):
        contrasts = [("candidate", "base")]
        if "copy" in arms:
            contrasts += [("candidate", "copy"), ("copy", "base")]
        for proposed, control in contrasts:
            a = arms[control]
            b = arms[proposed]
            pairs = list(zip(a, b, strict=True))
            require(all(int(x["trial"]) == int(y["trial"]) for x, y in pairs), "block alignment")
            r = dict(zip(("profile", "owners", "engine", "scale"), case, strict=True))
            r.update(n=len(pairs), numerator=proposed, denominator=control)
            for f in ("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns", "switches"):
                x = [float(d[f]) for d in a]
                y = [float(d[f]) for d in b]
                require(min(x) > 0, "zero denominator")
                ratios = [q / p for p, q in zip(x, y, strict=True)]
                r["median_" + f] = round(median(ratios), 5)
                r["sum_" + f] = round(sum(y) / sum(x), 5)
                r["lower_" + f] = sum(v < 1 for v in ratios)
            for key, arm in (("control", a), ("proposed", b)):
                r[key + "_stall_windows"] = sum(int(d["stall_moves"]) > 0 for d in arm)
                r[key + "_steal_windows"] = sum(int(d["steal_ticks"]) > 0 for d in arm)
            yield r


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--triples", action="store_true")
    p.add_argument("--binaries", type=Path, nargs=2)
    a = p.parse_args()
    if a.binaries:
        if not a.triples or a.path.suffix == ".gz":
            p.error("collection requires --triples and a fresh .csv path")
        collect(*map(Path.resolve, a.binaries), a.path)
    with (gzip.open(a.path, "rt") if a.path.suffix == ".gz" else a.path.open()) as f:
        rows = list(compare(replay(csv.DictReader(f), a.triples)))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
