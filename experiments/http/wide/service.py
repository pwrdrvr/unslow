"""Two implementations of an eight-item order, on separate web, oha and price CPUs."""

import argparse
from collections import defaultdict
import gzip
from pathlib import Path

import orders
import report
import run
import screen
from wide import audit, effects, plan, transfers, width

SEEDS = (261227337, 261227338)
# Offered requests/s, completed requests per launch. Zero removes pacing.
RATES = {"light": (50000, 32768), "busy": (125000, 65536), "max": (0, 131072)}
ARMS = tuple((e, route) for e in plan.ENGINES for route in ("fork", "quote"))


def cases(seed):
    run.require(seed in SEEDS, "unexpected order")
    for block in range(8):
        for name in orders.shuffle(RATES, seed, block, "basket-load"):
            qps, jobs = RATES[name]
            for pos, (e, route) in enumerate(orders.order(ARMS, seed, block, name)):
                yield dict(
                    seed=seed,
                    stage="traffic",
                    panel="split",
                    case=f"{name}-{route}",
                    route=route,
                    block=block,
                    position=pos,
                    arm=e,
                    server=plan.ENGINES[e],
                    workers=16,
                    client="oha",
                    size=0,
                    jobs=jobs,
                    lanes=128,
                    qps=qps,
                    smoke=False,
                )


def read(root):
    rows = []
    for seed in SEEDS:
        with gzip.open(root / f"service-{seed}.jsonl.gz", "rt") as stream:
            rows.extend(width.read(stream, cases(seed)))
    for r in rows:
        run.require(r["machine"] == rows[0]["machine"], "machine changed")
        run.require(r["binaries"] == rows[0]["binaries"], "changed software")
        run.require(r["load"]["process_ns"] >= r["load"]["elapsed_ns"], "process clock")
        run.require("min_calls" in r["web"] and "min_calls" in r["catalog"], "no socket ranges")
    return rows


def grouped(rows):
    blocks = defaultdict(dict)
    for row in rows:
        s = row["spec"]
        name = s["case"].split("-")[0]
        slot = blocks[str(s["seed"]), name, s["block"]]
        key = s["arm"], s["route"]
        run.require(key not in slot, "duplicate arm")
        slot[key] = row
    groups = defaultdict(list)
    for (seed, name, _), slot in sorted(blocks.items()):
        run.require(set(slot) == set(ARMS), "incomplete order")
        for route in ("fork", "quote"):
            for a, b in ("TU", "SH", "TS", "UH", "US"):
                groups[seed, f"{name}-{route}", a, b].append((slot[a, route], slot[b, route]))
        for engine in plan.ENGINES:
            a, b = slot[engine, "fork"], slot[engine, "quote"]
            for k in ("jobs", "lanes", "qps", "workers", "server", "client"):
                run.require(a["spec"][k] == b["spec"][k], "unmatched app")
            for k in ("status", "errors", "received", "jobs"):
                run.require(a["load"][k] == b["load"][k], "unequal reply counts")
            run.require(a["masks"] == b["masks"], "unequal CPU allowances")
            groups[seed, name, engine + "-fork", engine + "-inline"].append((a, b))
    return groups


def fixed(rows):
    """Keep all paced launches, including any that missed the offered rate."""
    for (seed, case, a, b), pairs in grouped(rows).items():
        qps = pairs[0][0]["spec"]["qps"]
        if not qps:
            continue
        stats = [(report.costs(x), report.costs(y)) for x, y in pairs]
        run.require(len(stats) == 8, "incomplete paced run")
        cpu, rate, tail, last = screen.compare(stats)

        def holds(x, y):
            return (
                min(x["rate"], y["rate"]) >= 0.98 * qps
                and y["total_cpu_ns"] <= 0.95 * x["total_cpu_ns"]
                and y["p99_us"] <= 1.05 * x["p99_us"]
                and y["p999_us"] <= 1.1 * x["p999_us"]
            )

        yield dict(
            seed=seed,
            case=case,
            before=a,
            after=b,
            qps=qps,
            before_min_rps=round(min(x["rate"] for x, _ in stats), 2),
            after_min_rps=round(min(y["rate"] for _, y in stats), 2),
            both_on_target=sum(min(x["rate"], y["rate"]) >= 0.98 * qps for x, y in stats),
            cpu_ratio=round(cpu, 6),
            rate_ratio=round(rate, 6),
            p99_ratio=round(tail, 6),
            p999_ratio=round(last, 6),
            pairs_saving_cpu_within_limits=sum(holds(x, y) for x, y in stats),
        )


def output(root, check):
    rows = read(root)
    audit.save(root, rows, check, "service-")
    metrics = list(report.paired(rows, grouping=grouped))
    maximum = [r for r in rows if not r["spec"]["qps"]]
    for key, series in (
        ("pairs", metrics),
        ("medians", transfers.per_arm(rows)),
        ("screen", screen.evaluate(maximum, grouping=grouped)),
        ("fixed", fixed(rows)),
        ("orders", effects.sensitivity(grouped(rows))),
    ):
        file = root / ("service-" + key + ".csv.gz")
        data = report.table(series).encode()
        if check or file.exists():
            run.require(gzip.decompress(file.read_bytes()) == data, "different " + key)
        else:
            with file.open("xb") as f:
                f.write(gzip.compress(data, mtime=0))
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
