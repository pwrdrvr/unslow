"""Check unmodified scheduler probes across peer policies."""
import argparse
from collections import defaultdict
import csv
from itertools import permutations
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "compat/tokio"))
from audit import sha
from compare import run_one
from report import read, require, SHA
from stage import REV, sources

# Rounds and useful operations in the pinned source. All rows have exactly
# one primary sample per operation and no secondary population.
WORK = {"ping": (2000000, 2000000), "chain": (600000, 600000), "mutex": (1000, 64000),
        "selfwake": (1000, 64000), "local": (30000, 1920000), "tiny": (100000, 375000),
        "cancel": (10000, 10000), "lanes": (200000, 1600000)}
RUNS = {"handover": ("base", "parks", "replies"), "lanes": ("base", "replies"),
        "reciprocal": ("base", "replies"), "linked": ("base", "linked"),
        "steady": ("base", "linked")}


def plan(suite, arms=None):
    if suite == "handover":
        cells, count = [("lanes", n) for n in (1, 2, 4, 8, 12)], 6
    elif suite in ("lanes", "linked"):
        cells, count = [("lanes", n) for n in (4, 8, 12)], 20
    else:
        cells = [(case, n) for n in (1, 4, 12) for case in WORK if case != "lanes"]
        count = 6
    orders = list(permutations(arms if arms is not None else RUNS[suite]))
    rand = random.Random(261229)
    draw = {k: rand.sample(orders, len(orders)) * (count // len(orders)) for k in cells}
    for i in range(count):
        for case, n in rand.sample(cells, len(cells)):
            for pos, key in enumerate(draw[case, n][i]):
                yield i, pos, key, case, n


def collect(path, suite, folder, source, arms=None):
    if arms is None:
        arms = RUNS[suite]
    collect_plan(path, folder, source, arms, plan(suite, arms))


def collect_plan(path, folder, source, arms, jobs):
    require(sys.platform == "linux", "collect on Linux")
    require(not any(key.startswith("PROBE_") for key in os.environ), "probe override")
    list(sources(source.resolve()))
    sys.path.insert(0, str(source / "benches/scheduler"))
    programs = {key: folder.resolve() / f"{key}-probe" for key in arms}
    ids = {k: sha(p) for k, p in programs.items()}
    require(len(set(ids.values())) == len(ids), "duplicate program")
    with path.open("x") as out:
        for rep, pos, key, case, n in jobs:
            b = ("owner", "probe")
            result, = run_one("probes", {b: programs[key]}, {b: ids[key]},
                              (rep, n, case, *b, pos), 1, False)
            result["variant"] = key
            print(json.dumps(result, separators=(",", ":")), file=out, flush=True)


def verify(suite, rows, arms=None):
    return verify_plan(plan(suite, arms), rows, WORK)


def verify_plan(jobs, rows, work):
    entries = defaultdict(dict)
    hashes = {}
    for job, r in zip(jobs, rows, strict=True):
        i, pos, key, case, n = job
        require((r["rep"], r["position"], r["variant"], r["case"], r["n"]) == job, "order")
        code = r["binary_sha256"]
        require(SHA.fullmatch(code) and hashes.setdefault(key, code) == code, "binary")
        rounds, ops = work[case]
        require((r["rounds"], r["ops"], r["samples"], r["secondary"]) == (rounds, ops, ops, 0),
                "wrong work")
        require((r["source"], r["flavor"], r["event_interval"], r["no_lifo"]) ==
                (REV, "probe", 61, False), "settings")
        require(len(r["workers"]) == n and all(len(w) == 10 for w in r["workers"]), "workers")
        require(len(r["ns"]) == 4 and r["ns"] == sorted(r["ns"]) and r["ns"][0] >= 0, "tails")
        require(0 < r["seconds"] < math.inf and 0 < r["cpu_ns"] < math.inf, "timing")
        require(r["platform"] == "linux" and 0 <= r["steal_ticks"] <= r["host_ticks"], "host")
        require(min(r["user"], r["sys"], r["vol"], r["invol"]) >= 0, "process counters")
        if case == "lanes":
            require(len(r["lanes"]) == 8 and min(r["lanes"]) > 0, "missing lanes")
        entries[case, n, key][i] = r
    require(len(set(hashes.values())) == len(hashes), "same executable")
    return entries


def summarize(entries):
    for (case, n, arm), group in sorted(entries.items()):
        ranks = [sorted(r["lanes"]) for r in group.values()] if case == "lanes" else []
        metrics = [(r["cpu_ns"]/r["ops"], r["seconds"]*1e9/r["ops"], r["ns"][1], r["ns"][2],
                    r["user"]*1000, r["sys"]*1000, r["vol"], r["invol"], sum(w[3] for w in r["workers"]))
                   for r in group.values()]
        cell = dict(case=case, workers=n, arm=arm, blocks=len(group))
        columns = "cpu_ns_op ns_op p99_ns p999_ns user_ms system_ms vol invol parks".split()
        cell.update({k: round(median(v), 4) for k, v in zip(columns, zip(*metrics), strict=True)})
        if ranks:
            cell.update(last_ms=round(median(x[-1] for x in ranks)/1e6, 4),
                        second_ms=round(median(x[-2] for x in ranks)/1e6, 4),
                        worst_ms=round(max(x[-1] for x in ranks)/1e6, 4),
                        late_2x=sum(x[-1] > 2*median(x) for x in ranks),
                        late_500ms=sum(x[-1] > 500000000 for x in ranks))
        cell["steal_windows"] = sum(r["steal_ticks"] > 0 for r in group.values())
        yield cell


def matched(entries):
    for (case, n, arm), group in sorted(entries.items()):
        if arm == "base":
            continue
        base = entries[case, n, "base"]
        result = dict(case=case, workers=n, arm=arm, pairs=len(group))
        for name, key in (("cpu", lambda r: r["cpu_ns"]),
                          ("elapsed", lambda r: r["seconds"]),
                          ("p99", lambda r: r["ns"][1]),
                          ("p999", lambda r: r["ns"][2])):
            changes = [100 * (key(r) / key(base[i]) - 1) for i, r in group.items()]
            result[name + "_pct"] = round(median(changes), 4)
            result[name + "_min"] = round(min(changes), 4)
            result[name + "_max"] = round(max(changes), 4)
            result[name + "_lower"] = sum(x < 0 for x in changes)
        yield result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=RUNS)
    parser.add_argument("data", type=Path)
    parser.add_argument("--bin", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--paired", action="store_true")
    args = parser.parse_args()
    if args.bin or args.source:
        if not args.bin or not args.source:
            parser.error("collect with both --source and --bin")
        collect(args.data, args.suite, args.bin, args.source)
    table = matched if args.paired else summarize
    rows = list(table(verify(args.suite, read(args.data))))
    w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
