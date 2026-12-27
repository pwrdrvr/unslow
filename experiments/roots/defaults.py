"""Check default behavior with the exact original compare client and a duplicate control."""
import argparse
import csv
from hashlib import sha256
import gzip
from itertools import chain
from pathlib import Path
import random

from compare_roots import check, run_plan, summarize, table


HERE = Path(__file__).resolve().parent
# Reference and repeat launch the same bytes with the same arguments.
BINS = {"reference": "reference", "repeat": "reference",
        "default": "unmodified", "base": "root_compare"}
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
PROFILES = (("chain", 1), ("yield", 1), ("skew", 1), ("chain", 4),
            ("light33", 4), ("inject", 4), ("fanout", 8), ("chain", 8),
            ("echo", 8), ("light24", 8), ("light33", 12), ("light24", 12))
BLOCKS = 12
CONTRASTS = (("reference", "repeat"), ("reference", "default"), ("repeat", "default"),
             ("reference", "base"), ("default", "base"))


def plan(rep):
    sections = list(enumerate(PROFILES))
    random.Random(261630 + rep).shuffle(sections)
    for i, (profile, n) in sections:
        shift = random.Random(261639 + i + 100 * (rep // 4)).randrange(4)
        seq = ORDERS[(shift + rep) % 4]
        for slot, k in enumerate(seq):
            yield dict(profile=profile, budget=n, pool=1, block=rep, position=slot,
                       arm=tuple(BINS)[k], engine="unslow1")


def validate(rows):
    targets = {}
    schedule = chain.from_iterable(plan(i) for i in range(BLOCKS))
    for row, expected in zip(rows, schedule, strict=True):
        check(row, expected)
        digest = row["binary"]
        name = BINS[row["arm"]]
        if len(bytes.fromhex(digest)) != 32 or digest != targets.setdefault(name, digest):
            raise ValueError("changed executable or different repeat")
    if len(set(targets.values())) != 3:
        raise ValueError("expected three different binaries")
    return targets


def replay(root, write):
    path = root / "defaults.csv.gz"
    results = root / "default_pairs.csv"
    rows = []
    if write:
        for i in range(BLOCKS):
            with (root / f"defaults-{i}.csv").open() as fh:
                rows.extend(csv.DictReader(fh))
    else:
        with gzip.open(path, "rt") as fh:
            rows = list(csv.DictReader(fh))
    targets = validate(rows)
    # Reuse *both* original executables exactly.
    with gzip.open(root / "roots.csv.gz", "rt") as fh:
        for row in csv.DictReader(fh):
            if row["arm"] in ("reference", "base") and row["binary"] != targets[BINS[row["arm"]]]:
                raise ValueError("control binary does not match first panel")
    contrasts = table(list(summarize(rows, CONTRASTS)))
    if write:
        path.write_bytes(gzip.compress(table(rows), mtime=0))
        results.write_bytes(contrasts)
    if results.read_bytes() != contrasts:
        raise ValueError("different comparison")
    print(len(rows), "default checks", sum(int(r["jobs"]) for r in rows), "jobs",
          sum(int(r["steal_ticks"]) for r in rows), "steal ticks in",
          sum(int(r["host_ticks"]) for r in rows), "host ticks", targets["unmodified"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=HERE)
    parser.add_argument("--run", action="store_true", help="collect all blocks")
    args = parser.parse_args()
    if args.run:
        files = {name: sha256((args.root / name).read_bytes()).hexdigest()
                 for name in set(BINS.values())}
        if len(set(files.values())) != 3:
            raise ValueError("need three executables")
        for b in range(BLOCKS):
            run_plan(args.root, args.root / f"defaults-{b}.csv", list(plan(b)), BINS)
    replay(args.root, args.run)
