"""Unmodified upstream probes and Criterion cases for external submission."""
import argparse
import csv
from itertools import permutations
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "peers"))
import peer_cases as app
from compare import measure

WORK = {"inject": (10000, 10000), "remote": (10000, 640000), "burst": (400, 32900),
        "dispatch": (10000, 10000), "tiny": (100000, 375000)}
CASES = ("spawn_many_remote_idle", "spawn_many_remote_busy1", "spawn_many_remote_busy2")


def probes(arms):
    cells = [(case, n) for n in [1, 4, 8, 12] for case in WORK]
    orders = list(permutations(arms))
    rng = random.Random(261229)
    series = {z: rng.sample(orders, len(orders))*3 for z in cells}
    for i in range(6):
        for case, n in rng.sample(cells, len(cells)):
            for pos, key in enumerate(series[case, n][i]):
                yield i, pos, key, case, n


def plan(arms):
    for i in range(6):
        for pos, arm in enumerate(arms if not i % 2 else reversed(arms)):
            yield i, pos, arm


def collect(path, folder, source, arms):
    app.require(sys.platform == "linux", "collect on Linux")
    list(app.sources(source.resolve()))
    sys.path.insert(0, str(source / "benches/scheduler"))
    from matrix import CRITERION
    app.require(CASES == tuple(x for x in CRITERION if x.startswith("spawn_many_remote_")),
                "case names")
    with path.open("x") as stream:
        for i, pos, label in plan(arms):
            binary = (folder / (label + "-criterion")).resolve()
            with tempfile.TemporaryDirectory() as tmp:
                cmd = [binary, "--bench", "--noplot", "spawn_many_remote_"]
                _, _, usage = measure(cmd, dict(os.environ, CRITERION_HOME=tmp), 150)
                estimates = {}
                for case in CASES:
                    with Path(tmp, case, "new/estimates.json").open() as src:
                        estimates[case] = json.load(src)["median"]["point_estimate"]
                print(json.dumps(dict(rep=i, position=pos, variant=label,
                                      binary_sha256=app.sha(binary), median_ns=estimates,
                                      **usage)), file=stream, flush=True)


def criterion(rows, arms):
    pairs = {case: {} for case in CASES}
    digests = {}
    for r, job in zip(rows, plan(arms), strict=True):
        i, pos, label = job
        app.require((r["rep"], r["position"], r["variant"]) == job, "order")
        code = r["binary_sha256"]
        app.require(app.SHA.fullmatch(code) and digests.setdefault(label, code) == code, "build")
        app.require(r["platform"] == "linux" and 0 <= r["steal_ticks"] < r["host_ticks"], "host")
        app.require(r["wall"] > 0 and min(r["user"], r["sys"], r["vol"], r["invol"]) >= 0,
                    "process counters")
        app.require(set(r["median_ns"]) == set(CASES), "cases")
        for key, val in r["median_ns"].items():
            app.require(0 < val < math.inf, "estimate")
            pairs[key].setdefault(i, {})[label] = val
    app.require(len(set(digests.values())) == 2, "same program")
    for case, data in pairs.items():
        base, exp = ([row[key] for row in data.values()] for key in arms)
        deltas = [100*(b/a-1) for a, b in zip(base, exp)]
        yield dict(case=case, n=len(base), base_ns=round(median(base), 1),
                   grouped_ns=round(median(exp), 1), paired_pct=round(median(deltas), 2),
                   low_pct=round(min(deltas), 2), high_pct=round(max(deltas), 2),
                   favorable=sum(v < 0 for v in deltas))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("criterion", "probes"))
    parser.add_argument("data", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--bin", type=Path)
    parser.add_argument("--policy", choices=("external", "ramp"), default="external")
    parser.add_argument("--paired", action="store_true")
    args = parser.parse_args()
    arms = ("base", args.policy)
    if args.bin or args.source:
        if not args.bin or not args.source:
            parser.error("provide both --bin and --source to collect")
        if args.suite == "criterion":
            collect(args.data, args.bin, args.source, arms)
        else:
            app.collect_plan(args.data, args.bin, args.source, arms, probes(arms))
    raw = app.read(args.data)
    if args.suite == "criterion":
        rows = list(criterion(raw, arms))
    else:
        table = app.matched if args.paired else app.summarize
        rows = list(table(app.verify_plan(probes(arms), raw, WORK)))
    w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
