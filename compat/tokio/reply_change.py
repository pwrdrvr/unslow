"""Six matched treatments for an intentional yield following a reply."""
import argparse
from collections import defaultdict
import csv
from itertools import product
import json
import os
from pathlib import Path
import random
from statistics import median
import sys

import replies as app
from compare import run_one
from report import read, require
from stage import sha, sources

ENGINES = ("stock", "before", "after")
ARMS = tuple(product(ENGINES, ("probe", "narrow")))
CELLS = tuple(product(app.CASES, app.WIDTHS))
CONTRASTS = [
    ("stock-probe", "stock-narrow"),
    ("before-probe", "after-probe"),
    ("before-narrow", "after-narrow"),
    ("after-probe", "after-narrow"),
    ("stock-narrow", "after-narrow"),
]


def schedule():
    rng = random.Random(261258)
    arms = {cell: rng.sample(ARMS, 6) for cell in CELLS}
    offsets = {cell: rng.sample(range(6), 6) for cell in CELLS}
    for rep in range(6):
        for case, n in rng.sample(CELLS, len(CELLS)):
            cell = case, n
            for pos, rank in enumerate((0, 1, 5, 2, 4, 3)):
                arm = arms[cell][(offsets[cell][rep] + rank) % 6]
                yield rep, n, case, *arm, pos


def identity(before, after):
    app.check_build(before, app.SOURCE_TREE)
    app.check_build(after, app.CHANGED_TREE)
    codes = {}
    for engine, mode in ARMS:
        label = "stock" if engine == "stock" else "owner"
        m = after if engine == "after" else before
        codes[engine, mode] = m[f"bin/{label}/{mode}"]
    require(len(set(codes.values())) == 6, "expected six distinct binaries")
    return codes


def execute(before, after, dest, half):
    require(sys.platform == "linux", "dedicated Linux guest")
    require(not any(k.startswith("PROBE_") for k in os.environ), "remove probe overrides")
    list(sources(before / "source"))
    list(sources(after / "source"))
    sys.path.insert(0, str(before / "source/benches/scheduler"))
    codes = identity(*(json.loads((p / "replies.json").read_text()) for p in (before, after)))
    bins = {}
    for k, digest in codes.items():
        engine, mode = k
        tree = after if engine == "after" else before
        label = "stock" if engine == "stock" else "owner"
        bins[k] = tree / "bin" / label / mode
        require(sha(bins[k]) == digest, "compiled program changed")
    with dest.open("x") as f:
        for job in schedule():
            if job[0] // 3 != half:
                continue
            row, = run_one("edits", bins, codes, job, 1, False)
            row["variant"] = job[3]
            print(json.dumps(row, sort_keys=True, separators=(",", ":")), file=f, flush=True)


def validate(rows, before, after):
    codes = identity(before, after)
    groups = defaultdict(list)
    for job, row in zip(schedule(), rows, strict=True):
        rep, n, case, engine, mode, pos = job
        app.check_row(row, rep, n, case, engine, mode, pos, codes[engine, mode])
        groups[case, n, engine + "-" + mode].append(row)
    return groups


def contrasts(groups):
    for case, n in CELLS:
        for a, b in CONTRASTS:
            old, new = ([app.measures(r) for r in groups[case, n, t]] for t in (a, b))
            for k in old[0]:
                pairs = [(x[k], y[k]) for x, y in zip(old, new, strict=True)]
                pct = k == "delayed_pct"
                changes = [y-x if pct else 100*(y/x-1) for x, y in pairs if pct or x]
                valid = len(changes) == len(pairs)
                yield dict(case=case, workers=n, reference=a, compared=b, metric=k,
                           base=round(median(x for x, _ in pairs), 4),
                           other=round(median(y for _, y in pairs), 4),
                           reduced=sum(y < x for x, y in pairs), unit="pp" if pct else "%",
                           paired=round(median(changes), 5) if valid else "",
                           low=round(min(changes), 5) if valid else "",
                           high=round(max(changes), 5) if valid else "")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("before", type=Path, help="build directory for collection, manifest for replay")
    p.add_argument("after", type=Path)
    p.add_argument("--collect", type=int, choices=(0, 1))
    args = p.parse_args()
    if args.collect is not None:
        execute(args.before.resolve(), args.after.resolve(), args.data, args.collect)
    else:
        grouped = validate(read(args.data), json.loads(args.before.read_text()),
                           json.loads(args.after.read_text()))
        rows = list(contrasts(grouped))
        w = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
