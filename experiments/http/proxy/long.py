"""Longer matched check of the two four-worker Pingora pools and both upstream policies."""

import argparse
import gzip
import json
from pathlib import Path

import orders
import report
import run
import screen
from proxy import reuse, trial, matrix

SEEDS = (261227815, 261227816)
JOBS = 80000


def plan(seed):
    for block in range(8):
        labels = [(a, b) for a in "TU" for b in reuse.POLICIES]
        for i, (label, policy) in enumerate(orders.order(labels, seed, block, "persistent")):
            yield dict(seed=seed, width=4, block=block, arm=label, position=i, policy=policy)


def validate(row, spec):
    matrix.validate(row, spec, jobs=JOBS)
    run.require(row["web"]["policy"] == spec["policy"], "policy")
    run.require("min_calls" in row["catalog"], "missing per-origin socket counts")
    if spec["policy"] == "per-client":
        run.require(row["web"]["warm_opens"] >= 20, "upstream groups")
        if row["catalog"]["connections"] == 20:
            run.require(
                row["catalog"]["min_calls"] == row["catalog"]["max_calls"] == 4008, "connections"
            )


def collect(path, seed):
    def hashes():
        return dict(
            T=run.sha(trial.OUT / "proxy-T"),
            U=run.sha(trial.OUT / "proxy-U"),
            peer=run.sha(run.BIN),
        )

    before = hashes()
    with path.open("x") as f:
        for s in plan(seed):
            out = trial.trial(
                s["arm"], True, [0, 1, 2, 3], [4, 5], [6, 7], JOBS, policy=s["policy"]
            )
            row = dict(out, spec=s, binaries=before)
            validate(row, s)
            f.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            f.flush()
            print(seed, s["block"], s["arm"], s["policy"], row["web"]["timed_opens"], flush=True)
    run.require(hashes() == before, "program changed")


def groups(rows):
    table = {
        (r["spec"]["seed"], r["spec"]["block"], r["engine"], r["web"]["policy"]): r for r in rows
    }
    run.require(len(table) == len(rows), "duplicate")
    out = {}
    for seed in SEEDS:
        for a, b in [(("T", p), ("U", p)) for p in reuse.POLICIES] + [
            ((e, "shared"), (e, "per-client")) for e in "TU"
        ]:
            out[str(seed), "4", "-".join(a), "-".join(b)] = [
                (table[seed, i, *a], table[seed, i, *b]) for i in range(8)
            ]
    return out


def verify(folder, check):
    rows = []
    for seed in SEEDS:
        with gzip.open(folder / f"{seed}.jsonl.gz", "rt") as f:
            for line, spec in zip(f, plan(seed), strict=True):
                row = json.loads(line)
                validate(row, spec)
                if rows:
                    run.require(row["binaries"] == rows[0]["binaries"], "changed program")
                rows.append(row)
    metrics = list(report.paired(rows, grouping=groups))
    for name, data in (
        ("connections", reuse.counts(rows)),
        ("pairs", metrics),
        ("screen", screen.evaluate(rows, grouping=groups)),
    ):
        path = folder / f"long-{name}.csv"
        body = report.table(data).encode()
        if check:
            run.require(path.read_bytes() == body, "different " + name)
        else:
            with path.open("xb") as f:
                f.write(body)
    report.grid(metrics, show_all=True)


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
