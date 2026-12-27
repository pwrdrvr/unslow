"""Separate opens before and during the proxy interval. Keep every observation."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median

import orders
import report
import run
import screen
from proxy import matrix, trial

SEEDS = (261227813, 261227814)
POLICIES = ("shared", "per-client")


def plan(seed):
    for block in range(8):
        for width in orders.shuffle((1, 4), seed, block, "width"):
            for pos, label in enumerate(orders.order(matrix.ARMS, seed, block, width)):
                for index, policy in enumerate(orders.order(POLICIES, seed, block, width, label)):
                    yield dict(
                        seed=seed,
                        block=block,
                        width=width,
                        arm=label,
                        position=pos,
                        policy=policy,
                        index=index,
                    )


def validate(row, spec):
    matrix.validate(row, spec)
    w = row["web"]
    run.require(w["policy"] == spec["policy"], "reuse policy")
    if spec["policy"] == "per-client":
        run.require(w["warm_opens"] >= row["lanes"], "one upstream group per client")


def collect(path, seed):
    def hashes():
        return dict(
            T=run.sha(trial.OUT / "proxy-T"),
            U=run.sha(trial.OUT / "proxy-U"),
            peer=run.sha(run.BIN),
        )

    before = hashes()
    with path.open("x") as f:
        for spec in plan(seed):
            if spec["position"] == spec["index"] == 0:
                print(seed, spec["block"], spec["width"], flush=True)
            row = trial.trial(
                *matrix.ARMS[spec["arm"]],
                list(range(spec["width"])),
                [4, 5],
                [6, 7],
                20000,
                policy=spec["policy"],
            )
            data = dict(row, spec=spec, binaries=before)
            validate(data, spec)
            f.write(json.dumps(data, separators=(",", ":"), sort_keys=True) + "\n")
            f.flush()
    run.require(before == hashes(), "program changed")


def read(folder):
    rows = []
    for seed in SEEDS:
        with gzip.open(folder / f"{seed}.jsonl.gz", "rt") as f:
            for line, spec in zip(f, plan(seed), strict=True):
                row = json.loads(line)
                validate(row, spec)
                if rows:
                    run.require(rows[0]["binaries"] == row["binaries"], "binary changed")
                rows.append(row)
    return rows


def groups(rows):
    index = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        k = str(s["seed"]), str(s["width"]), s["block"]
        name = s["arm"] + ("-fixed" if s["policy"] == "per-client" else "-shared")
        run.require(name not in index[k], "duplicate")
        index[k][name] = r
    pairs = defaultdict(list)
    for (seed, width, _), v in sorted(index.items()):
        for suffix in ("-fixed", "-shared"):
            for a, b in ("TU", "SH", "TS", "UH"):
                pairs[seed, width, a + suffix, b + suffix].append((v[a + suffix], v[b + suffix]))
        for arm in matrix.ARMS:
            a, b = arm + "-shared", arm + "-fixed"
            pairs[seed, width, a, b].append((v[a], v[b]))
    return pairs


def counts(rows):
    groups = defaultdict(list)
    for r in rows:
        s = r["spec"]
        groups[s["seed"], s["width"], s["arm"], s["policy"]].append(r)
    for (seed, n, label, policy), block in sorted(groups.items()):
        cold = [r["web"]["timed_opens"] for r in block]
        warm = [r["web"]["warm_opens"] for r in block]
        yield dict(
            seed=seed,
            width=n,
            arm=label,
            policy=policy,
            trials=len(block),
            requests=sum(r["jobs"] for r in block),
            warm_min=min(warm),
            warm_max=max(warm),
            warm_opens=sum(warm),
            timed_min=min(cold),
            timed_max=max(cold),
            timed_median=median(cold),
            timed_opens=sum(cold),
            no_new_opens=cold.count(0),
            clean=sum(
                a == row["lanes"] and b == 0 for row, a, b in zip(block, warm, cold, strict=True)
            ),
        )


def verify(folder, check):
    rows = read(folder)
    for name, values in (
        ("connections", counts(rows)),
        ("pairs", report.paired(rows, grouping=groups)),
        ("screen", screen.evaluate(rows, grouping=groups)),
    ):
        path = folder / f"{name}.csv"
        data = report.table(values).encode()
        if check:
            run.require(path.read_bytes() == data, "changed " + name)
        else:
            with path.open("xb") as f:
                f.write(data)
    for policy in POLICIES:
        part = [r for r in counts(rows) if r["policy"] == policy]
        print(
            policy,
            {
                k: sum(r[k] for r in part)
                for k in (
                    "trials",
                    "requests",
                    "warm_opens",
                    "timed_opens",
                    "no_new_opens",
                    "clean",
                )
            },
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--seed", type=int, choices=SEEDS)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    if args.seed:
        collect(args.path, args.seed)
    else:
        verify(args.path, args.check)
