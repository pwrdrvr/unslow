"""Check or run four reference-transfer ideas in two independent screens."""
import argparse
from collections import defaultdict
import csv
import gzip
from itertools import permutations, product
from pathlib import Path
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "scripts"))
import bench  # noqa: E402

CASES = tuple(product(("chain", "compute", "fanout", "yield", "inject", "echo", "skew"),
                      (1, 4, 8), ("unslow1", "unslow4")))
ARMS = {"wake": ("base", "once", "every"), "suspend": ("base", "park", "both")}


def plan(series):
    orders = tuple(permutations(ARMS[series]))
    for block in range(12):
        for offset in range(len(CASES)):
            index = (offset + block * 13) % len(CASES)
            profile, n, engine = CASES[index]
            for pos, arm in enumerate(orders[(block + index) % len(orders)]):
                yield block, pos, profile, n, engine, arm


def check(step, row):
    trial, pos, profile, n, engine, arm = step
    bench.require((int(row["trial"]), int(row["pos"]), row["profile"], row["arm"]) ==
                  (trial, pos, profile, arm), "unexpected label or position")
    bench.validate_row(row, profile, n, engine, bench.PROFILES[profile][1])
    bench.require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
                  "invalid switch count")
    bench.require(int(row["host_ticks"]) > 0, "missing host counter")


def collect(series, dest, root):
    with dest.open("x") as f:
        writer = None
        for step in plan(series):
            block, pos, profile, n, engine, arm = step
            case, *params = bench.PROFILES[profile]
            binary = root / arm / "target/release/examples/compare"
            cmd = ["taskset", "-c", f"0-{n-1}", str(binary), engine, case, str(n), *map(str, params)]
            t = bench.host_ticks()
            out = subprocess.check_output(cmd, text=True, timeout=45)
            counts = bench.host_delta(t, bench.host_ticks())
            row, = csv.DictReader(out.splitlines())
            row.update(counts, trial=block, pos=pos, profile=profile, arm=arm)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()
            check(step, row)


def group(series, rows):
    groups = defaultdict(lambda: defaultdict(list))
    for row, step in zip(rows, plan(series), strict=True):
        check(step, row)
        _, _, profile, n, engine, arm = step
        groups[profile, n, engine][arm].append(row)
    return groups


def summary(series, groups):
    for (profile, n, engine), g in sorted(groups.items()):
        for arm in ARMS[series][1:]:
            pairs = list(zip(g["base"], g[arm], strict=True))
            bench.require(all(x["trial"] == y["trial"] for x, y in pairs), "block mismatch")
            row = dict(series=series, profile=profile, budget=n, engine=engine, arm=arm, n=len(pairs))
            for field in ("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns", "switches"):
                ratios = [float(y[field]) / float(x[field]) for x, y in pairs]
                row[field] = round(median(ratios), 5)
                row["lower_" + field] = sum(x < 1 for x in ratios)
            for label, sub in (("base", g["base"]), ("test", g[arm])):
                for field in ("user_us", "sys_us", "host_ticks", "steal_ticks"):
                    row[label + "_" + field] = sum(int(r[field]) for r in sub)
                for field in ("steal_ticks", "stall_moves"):
                    row[label + "_" + field + "_runs"] = sum(int(r[field]) > 0 for r in sub)
            yield row


def read(series, path=None):
    path = path or HERE / (series + ".csv.gz")
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as f:
        return group(series, csv.DictReader(f))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--series", choices=ARMS)
    p.add_argument("--data", type=Path)
    p.add_argument("--run", type=Path, help="parent of the three assembled builds")
    a = p.parse_args()
    if a.data and not a.series:
        p.error("--data requires --series")
    if a.run:
        if not a.data or a.data.suffix != ".csv":
            p.error("--run requires a fresh --data path ending in .csv")
        collect(a.series, a.data, a.run)
    studies = [a.series] if a.series else ARMS
    rows = [r for s in studies for r in summary(s, read(s, a.data))]
    w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


if __name__ == "__main__":
    main()
