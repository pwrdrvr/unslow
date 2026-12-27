"""Fresh two-seed HTTP/1.1 run at four worker counts with the CPU masks fixed."""

import argparse
import gzip
from collections import defaultdict
from pathlib import Path
from statistics import median

import orders
import report
import run
import screen
from wide import audit, effects, holdout, plan, width

SEEDS = (261227335, 261227336)
WIDTHS = (4, 8, 16, 32)
ARMS = tuple(engine + str(n) for n in WIDTHS for engine in "TU")
# Same 64 KiB body and release client in all conditions.
ROUTES = {
    "echo": ("echo", 131072, 0),
    "upload": ("upload", 131072, 0),
    "paced": ("upload", 32768, 25000),
}


def cases(seed):
    run.require(seed in SEEDS, "order seed")
    for block in range(8):
        for name in orders.shuffle(ROUTES, seed, block, "transfers"):
            route, n, qps = ROUTES[name]
            for pos, arm in enumerate(orders.order(ARMS, seed, block, name)):
                yield dict(
                    seed=seed,
                    stage="traffic",
                    panel="pace32" if qps else "oha32",
                    case=name,
                    route=route,
                    block=block,
                    position=pos,
                    arm=arm,
                    server=plan.ENGINES[arm[0]],
                    workers=int(arm[1:]),
                    client="oha",
                    size=65536,
                    jobs=n,
                    lanes=128,
                    qps=qps,
                    smoke=False,
                )


def read(root):
    rows = []
    for seed in SEEDS:
        with gzip.open(root / f"transfers-{seed}.jsonl.gz", "rt") as f:
            batch = width.read(f, cases(seed))
            for r in batch:
                run.require("min_calls" in r["web"], "missing socket counters")
                run.require(r["load"]["process_ns"] >= r["load"]["elapsed_ns"], "process clock")
            rows.extend(batch)
    run.require(
        all(
            r["machine"] == rows[0]["machine"] and r["binaries"] == rows[0]["binaries"]
            for r in rows
        ),
        "machine or binary changed",
    )
    return rows


def grouped(rows):
    index = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        arm = s["arm"]
        slot = index[s["seed"], s["case"], s["block"]]
        run.require(arm not in slot, "duplicate launch")
        slot[arm] = r
    groups = defaultdict(list)
    for (seed, case, _), slot in sorted(index.items()):
        run.require(set(slot) == set(ARMS), "missing launch")
        for n in WIDTHS:
            a, b = f"T{n}", f"U{n}"
            groups[str(seed), case, a, b].append((slot[a], slot[b]))
    return groups


def selected(rows):
    # Choose fastest on the training seed only. At fixed offered demand
    # the target caps throughput so this selection would be misleading.
    options = tuple(tuple(e + str(n) for n in WIDTHS) for e in "TU")
    for route in ("echo", "upload"):
        yield from holdout.score(
            "transfers", route, SEEDS, options, [r for r in rows if r["spec"]["case"] == route]
        )


def per_arm(rows):
    index = defaultdict(list)
    for r in rows:
        s = r["spec"]
        index[s["seed"], s["case"], s["arm"]].append(r)
    for (seed, case, arm), items in sorted(index.items()):
        run.require(len(items) == 8, "block count")
        values = [report.costs(r) for r in items]
        # The checked client times requests after warmup. Only the oha
        # launcher records an independent full-process clock.
        process = ["process_ns" in r["load"] for r in items]
        run.require(all(process) or not any(process), "partial client process clock")
        yield dict(
            seed=seed,
            case=case,
            arm=arm,
            windows=len(values),
            steal=sum(r["steal"] for r in items),
            min_ms=round(min(r["load"]["elapsed_ns"] for r in items) / 1e6, 2),
            max_ms=round(max(r["load"]["elapsed_ns"] for r in items) / 1e6, 2),
            process_rate=round(
                median(r["load"]["jobs"] * 1e9 / r["load"]["process_ns"] for r in items), 3
            )
            if all(process)
            else "",
            **{k: round(median(v[k] for v in values), 6) for k in values[0]},
        )


def output(root, check):
    rows = read(root)
    audit.save(root, rows, check, "transfer-")
    metrics = list(report.paired(rows, grouping=grouped))
    rated = [r for r in rows if not r["spec"]["qps"]]
    for name, values in (
        ("pairs", metrics),
        ("medians", per_arm(rows)),
        ("screen", screen.evaluate(rated, grouping=grouped)),
        ("orders", effects.sensitivity(grouped(rows))),
        ("choices", selected(rows)),
    ):
        data = report.table(values).encode()
        path = root / ("transfer-" + name + ".csv.gz")
        if check or path.exists():
            run.require(gzip.decompress(path.read_bytes()) == data, "different " + name)
        else:
            with path.open("xb") as out:
                out.write(gzip.compress(data, mtime=0))
    report.grid(metrics, show_all=True)
    for r in selected(rows):
        print(
            r["case"],
            r["test"],
            r["stock"],
            r["unslow"],
            r["verdict"],
            r["wins"],
            [r[k + "_medians_pct"] for k in screen.FIELDS],
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--seed", type=int, choices=SEEDS)
    mode.add_argument("--check", action="store_true")
    args = p.parse_args()
    if args.seed:
        width.collect(args.path, schedule=lambda: cases(args.seed))
        with args.path.open() as f:
            print(len(width.read(f, cases(args.seed))), "verified launches")
    else:
        output(args.path, args.check)
