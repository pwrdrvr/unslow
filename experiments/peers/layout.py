"""Compare the same reply test with inline and separately allocated state."""
import argparse
import csv
from itertools import permutations
import json
import os
from pathlib import Path
import random
from statistics import median
import sys

import peer_cases as app
from report import require

CASES = (
    ("tiny", 1), ("tiny", 4), ("cancel", 4), ("local", 12), ("selfwake", 4),
    ("mutex", 12), ("chain", 1), ("ping", 1), ("lanes", 8), ("lanes", 12),
)
ARMS = ("base", "strict", "compact")


def plan():
    rng = random.Random(261230)
    orders = list(permutations(ARMS))
    series = {key: rng.sample(orders, 6) + rng.sample(orders, 6) for key in CASES}
    for i in range(12):
        for case, n in rng.sample(CASES, len(CASES)):
            for pos, arm in enumerate(series[case, n][i]):
                yield i, pos, arm, case, n


def collect(path, folder, source):
    require(sys.platform == "linux" and not any(k.startswith("PROBE_") for k in os.environ),
            "use Linux with the default probe options")
    list(app.sources(source.resolve()))
    sys.path.insert(0, str(source / "benches/scheduler"))
    cpus = os.sched_getaffinity(0)
    programs = {k: (folder / (k+"-probe")).resolve() for k in ARMS}
    ids = {k: app.sha(file) for k, file in programs.items()}
    require(len(set(ids.values())) == 3, "distinct executables")
    with path.open("x") as out:
        for i, pos, arm, case, n in plan():
            b = ("owner", "probe")
            try:
                if n == 1:
                    os.sched_setaffinity(0, {min(cpus)})
                r, = app.run_one("probes", {b: programs[arm]}, {b: ids[arm]},
                                 (i, n, case, *b, pos), 1, False)
                r.update(variant=arm, cpus=sorted(os.sched_getaffinity(0)))
            finally:
                os.sched_setaffinity(0, cpus)
            print(json.dumps(r, separators=(",", ":")), file=out, flush=True)


def observations(row):
    v = {"cpu_ns/op": row["cpu_ns"] / row["ops"],
         "wall_ns/op": row["seconds"] * 1e9 / row["ops"]}
    for pct, ns in zip(("p50_ns", "p99_ns", "p999_ns"), row["ns"]):
        v[pct] = ns
    if row["case"] == "lanes":
        v["slowest/median"] = max(row["lanes"]) / median(row["lanes"])
    return dict(v, vol=row["vol"], invol=row["invol"], cpu_user=row["user"], cpu_sys=row["sys"])


def report(rows):
    checked = app.verify_plan(plan(), rows, app.WORK)
    masks = {tuple(r["cpus"]) for (_, n, _), group in checked.items() if n != 1
             for r in group.values()}
    require(len(masks) == 1 and len(next(iter(masks))) > 1, "multicore affinity changed")
    cpus, = masks
    groups = {}
    for key, group in checked.items():
        for r in group.values():
            require(tuple(r["cpus"]) == (cpus[:1] if key[1] == 1 else cpus), "affinity")
        groups[key] = [observations(group[i]) for i in range(12)]
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("case n metric arm base after delta min max lower".split())
    for case, n in CASES:
        for k in ARMS[1:]:
            for m in groups[case, n, k][0]:
                a, b = ([d[m] for d in groups[case, n, j]] for j in ("base", k))
                changes = [100*(y/x-1) for x, y in zip(a, b) if x]
                d = [round(f(changes), 3) for f in (median, min, max)] if len(changes) == 12 else [""]*3
                out.writerow([case, n, m, k, round(median(a), 5), round(median(b), 5), *d,
                              sum(x > y for x, y in zip(a, b))])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    p.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.bin or args.source:
        if not args.bin or not args.source:
            p.error("supply both --bin and --source")
        collect(args.data, args.bin, args.source)
    report(app.read(args.data))
