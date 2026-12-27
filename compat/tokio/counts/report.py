"""Verify all complete scheduler_counts triples before reporting paired effects."""
from collections import defaultdict
from pathlib import Path
import argparse
import csv
import gzip
import json
import re
from statistics import median
import sys

from matrix import CASES, CONFIGS, WIDTHS, ROUNDS, check_window, plan, require


def read(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as stream:
        yield from map(json.loads, stream)


def check(rows, reps):
    require(reps >= 6 and reps % 6 == 0, "full six-way rotations required")
    groups = defaultdict(lambda: defaultdict(dict))
    binaries = {}
    for row, key in zip(rows, plan(0, reps), strict=True):
        check_window(row, key)
        arm = row["arm"]
        digest = row["binary"]
        require(re.fullmatch("[0-9a-f]{64}", digest) and
                binaries.setdefault(arm, digest) == digest, "binary drift")
        groups[row["case"], row["n"]][row["block"]][arm] = row
    require(len(set(binaries.values())) == len(CONFIGS), "three different executables")
    require(len(groups) == len(CASES) * len(WIDTHS), "case count")
    return groups


def metrics(row):
    operations = row["ops"]
    return dict(cpu_ns=row["cpu"] / operations, wall_ns=row["wall"] / operations,
                p50_ns=row["ns"][0], p99_ns=row["ns"][1], p999_ns=row["ns"][2],
                child_user_ns=row["user_us"] * 1000 / operations,
                child_system_ns=row["system_us"] * 1000 / operations,
                voluntary=row["vol"], involuntary=row["invol"])


def changes(groups):
    for (case, workers), blocks in sorted(groups.items()):
        for a, b in (("before", "after"), ("stock", "after"), ("stock", "before")):
            pairs = [block for _, block in sorted(blocks.items())]
            x, y = ([metrics(t[k]) for t in pairs] for k in (a, b))
            for key in x[0]:
                v = [(i[key], j[key]) for i, j in zip(x, y, strict=True)]
                delta = [100 * (j/i-1) for i, j in v if i]
                rel = {}
                unflagged = [100 * (j/i-1) for (i, j), trial in zip(v, pairs, strict=True)
                             if i and trial[a]["steal"] == trial[b]["steal"] == 0]
                if len(delta) == len(v):
                    omit = [median(delta[:m] + delta[m+1:]) for m in range(len(delta))]
                    rel = dict(change_pct=median(delta), low_pct=min(delta), high_pct=max(delta),
                               omit_min=min(omit), omit_max=max(omit))
                yield dict(case=case, workers=workers, left=a, right=b, metric=key,
                           before=median(i for i, j in v), after=median(j for i, j in v),
                           pairs=len(v), lower=sum(j < i for i, j in v), higher=sum(j > i for i, j in v),
                           unflagged=len(unflagged), unflagged_pct=median(unflagged) if unflagged else "",
                           **rel)


def report(groups):
    rows = list(changes(groups))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: round(value, 6) if isinstance(value, float) else value
                         for key, value in row.items()})
    samples = [r for cells in groups.values() for trials in cells.values() for r in trials.values()]
    print(len(samples), "processes,", ROUNDS, "rounds,", sum(r["ops"] for r in samples), "ops,",
          sum(bool(r["steal"]) for r in samples), "with steal,",
          sum(r["steal"] for r in samples), "ticks of", sum(r["ticks"] for r in samples), file=sys.stderr)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", type=Path)
    p.add_argument("--reps", type=int, default=24)
    args = p.parse_args()
    report(check(read(args.file), args.reps))
