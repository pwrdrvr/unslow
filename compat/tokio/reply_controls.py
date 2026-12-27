"""Replay the unmodified root workloads before and after the reply queue change."""
import argparse
from collections import defaultdict
import csv
import gzip
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("scripts", "experiments/peers")]

from bench import require
import recovery

METRICS = ("cpu_ns_job", "jobs_sec", "p50_ns", "p99_ns", "p999_ns",
           "user_us", "sys_us", "switches", "moves")


def pairs(rows):
    rows = list(rows)
    # Checks the fixed 42 cells, inputs, checksums, derived metrics, six
    # trials and AB/BA order before matching any observations.
    list(recovery.root(rows))
    for i in range(0, len(rows), 2):
        a, b = rows[i:i+2]
        if a["build"] != "base":
            a, b = b, a
        yield (a["profile"], int(a["budget"]), a["engine"]), (a, b)


def summary(tables):
    groups = defaultdict(list)
    for table in tables:
        for key, pair in pairs(table):
            groups[key].append(pair)
    for (profile, n, engine), trials in groups.items():
        row = dict(profile=profile, budget=n, engine=engine, pairs=len(trials))
        for field in METRICS:
            values = [(float(a[field]), float(b[field])) for a, b in trials]
            row[field + "_before"] = round(median(a for a, b in values), 4)
            row[field + "_after"] = round(median(b for a, b in values), 4)
            deltas = [100 * (b/a - 1) for a, b in values if a]
            row[field + "_pct"] = round(median(deltas), 3) if len(deltas) == len(trials) else ""
            row[field + "_lower"] = sum(b < a for a, b in values)
        for field in ("host_ticks", "steal_ticks"):
            row[field] = sum(int(m[field]) for t in trials for m in t)
        row["pairs_with_steal"] = sum(any(int(m["steal_ticks"]) for m in t) for t in trials)
        yield row


def read_rows(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", newline="") as f:
        return list(csv.DictReader(f))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path, nargs="+", help="six trials per file, same CPU policy")
    args = p.parse_args()
    require(len(set(d.resolve() for d in args.data)) == len(args.data), "repeated file")
    rows = list(summary(map(read_rows, args.data)))
    w = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
