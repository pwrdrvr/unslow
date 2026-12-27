"""Long transfers with two load generators. Compare servers only within a generator."""

import argparse
from collections import defaultdict
import gzip
from pathlib import Path

import orders
import report
import run
import screen
from wide import audit, effects, plan, transfers, width

SEEDS = (261227339, 261227340)
ROUTES = ("upload", "download", "echo")
CONFIGS = ("T8", "U8", "T32", "U32")
ARMS = tuple((client, arm) for client in ("hyper", "oha") for arm in CONFIGS)


def cases(seed):
    run.require(seed in SEEDS, "unknown seed")
    for block in range(8):
        for route in orders.shuffle(ROUTES, seed, block, "bulk"):
            for pos, (client, arm) in enumerate(orders.order(ARMS, seed, block, route)):
                external = client == "oha"
                yield dict(
                    seed=seed,
                    stage="traffic" if external else "server",
                    panel="oha32" if external else "shared",
                    case=f"{client}-{route}",
                    route=route,
                    block=block,
                    position=pos,
                    arm=arm,
                    server=plan.ENGINES[arm[0]],
                    workers=int(arm[1:]),
                    client="oha" if external else "tokio",
                    size=65536,
                    jobs=131072,
                    lanes=128,
                    qps=0,
                    smoke=False,
                )


def read(root):
    rows = []
    hashes = {}
    for seed in SEEDS:
        with gzip.open(root / f"bulk-{seed}.jsonl.gz", "rt") as f:
            rows.extend(width.read(f, cases(seed)))
    for r in rows:
        for k, v in r["binaries"].items():
            run.require(hashes.setdefault(k, v) == v, "changed executable")
        run.require(
            r["machine"] == rows[0]["machine"] and r["masks"] == rows[0]["masks"],
            "changed machine or mask",
        )
        run.require("min_calls" in r["web"], "missing socket counters")
        if r["spec"]["client"] == "oha":
            run.require(r["load"]["process_ns"] >= r["load"]["elapsed_ns"], "client clock")
    return rows


def grouped(rows):
    index = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        spot = index[str(s["seed"]), s["case"], s["block"]]
        run.require(s["arm"] not in spot, "duplicate arm")
        spot[s["arm"]] = r
    groups = defaultdict(list)
    for (seed, case, _), trials in sorted(index.items()):
        run.require(set(trials) == set(CONFIGS), "incomplete block")
        for a, b in (("T8", "U8"), ("T32", "U32"), ("T8", "T32"), ("U8", "U32"), ("T8", "U32")):
            groups[seed, case, a, b].append((trials[a], trials[b]))
    return groups


def output(root, check):
    rows = read(root)
    audit.save(root, rows, check, "bulk-")
    metrics = list(report.paired(rows, grouping=grouped))
    for key, series in (
        ("pairs", metrics),
        ("medians", transfers.per_arm(rows)),
        ("screen", screen.evaluate(rows, grouping=grouped)),
        ("orders", effects.sensitivity(grouped(rows))),
    ):
        path = root / ("bulk-" + key + ".csv.gz")
        body = report.table(series).encode()
        if check or path.exists():
            run.require(gzip.decompress(path.read_bytes()) == body, "different " + key)
        else:
            with path.open("xb") as f:
                f.write(gzip.compress(body, mtime=0))
    report.grid(metrics, show_all=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    op = parser.add_mutually_exclusive_group()
    op.add_argument("--seed", type=int, choices=SEEDS)
    op.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.seed:
        width.collect(args.path, schedule=lambda: cases(args.seed))
        with args.path.open() as f:
            print(len(width.read(f, cases(args.seed))), "verified launches")
    else:
        output(args.path, args.check)
