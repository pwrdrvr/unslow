"""Cross the scheduler and the key of Pingora's upstream HTTP/1.1 pool on 32 vCPUs."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path

import orders
import report
import run
import screen
from proxy import trial, reuse
from wide import plan, runner

SEEDS = (261227331, 261227332)
LANES = (20, 128)
ARMS = [(engine, policy) for engine in "TU" for policy in reuse.POLICIES]


def cases(smoke=False):
    for seed in SEEDS:
        for block in range(1 if smoke else 8):
            for n in orders.shuffle(LANES, seed, block, "clients"):
                labels = orders.order(ARMS, seed, block, n, "upstream")
                for pos, (engine, policy) in enumerate(labels):
                    yield dict(
                        seed=seed,
                        stage="proxy",
                        panel="proxy32",
                        case=str(n),
                        lanes=n,
                        width=32,
                        position=pos,
                        block=block,
                        arm=engine,
                        policy=policy,
                        smoke=smoke,
                        jobs=n * 8 if smoke else 40960,
                    )


def validate(r, spec):
    runner.validate(r, spec)
    w, c = r["web"], r["catalog"]
    run.require(w["policy"] == spec["policy"], "wrong upstream pool")
    run.require("min_calls" in c, "missing origin counters")
    if spec["policy"] == "per-client":
        run.require(w["warm_opens"] >= spec["lanes"], "missing client group")
        if c["connections"] == spec["lanes"]:
            run.require(
                c["min_calls"] == c["max_calls"] == spec["jobs"] // spec["lanes"] + 8,
                "incorrect origin requests per group",
            )


def collect(path, smoke, schedule=cases):
    machine = plan.machine()
    masks = plan.masks(machine["cores"], "proxy32")
    hashes = runner.identities("proxy", machine["arch"])
    with path.open("x") as f:
        for spec in schedule(smoke):
            data = trial.trial(
                spec["arm"],
                True,
                masks["server"],
                masks["client"],
                masks["prices"],
                spec["jobs"],
                spec["lanes"],
                policy=spec["policy"],
                workers=spec["width"],
            )
            row = dict(data, spec=spec, binaries=hashes, machine=machine)
            validate(row, spec)
            f.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
            f.flush()
    run.require(
        machine == plan.machine() and hashes == runner.identities("proxy", machine["arch"]),
        "machine or program changed",
    )


def grouped(rows):
    groups = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        k = (s["seed"], s["lanes"], s["block"])
        arm = (s["arm"], s["policy"])
        run.require(arm not in groups[k], "duplicate")
        groups[k][arm] = r
    comparisons = defaultdict(list)
    for (seed, n, _), group in sorted(groups.items()):
        for a, b in [(("T", p), ("U", p)) for p in reuse.POLICIES] + [
            ((e, "shared"), (e, "per-client")) for e in "TU"
        ]:
            comparisons[str(seed), str(n), "-".join(a), "-".join(b)].append((group[a], group[b]))
    return comparisons


def counts(rows):
    for n in LANES:
        part = [r for r in rows if r["lanes"] == n]
        for r in reuse.counts(part):
            matches = [
                a
                for a in part
                if a["web"]["policy"] == r["policy"]
                and a["spec"]["seed"] == r["seed"]
                and a["spec"]["width"] == r["width"]
                and a["engine"] == r["arm"]
            ]
            run.require(len(matches) == r["trials"], "group")
            yield dict(
                r, lanes=n, at_most_one_call=sum(a["catalog"]["at_most_one_call"] for a in matches)
            )


def read(path, expected):
    data = []
    with gzip.open(path, "rt") as f:
        for line, spec in zip(f, expected, strict=True):
            row = json.loads(line)
            validate(row, spec)
            if data:
                run.require(
                    row["machine"] == data[0]["machine"] and row["binaries"] == data[0]["binaries"],
                    "machine or program differs",
                )
            data.append(row)
    return data


def replay(root, check):
    data = read(root / "upstream.jsonl.gz", cases())
    metrics = list(report.paired(data, grouping=grouped))
    for name, rows in (
        ("counts", counts(data)),
        ("pairs", metrics),
        ("screen", screen.evaluate(data, grouping=grouped)),
    ):
        file = root / f"upstream-{name}.csv"
        raw = report.table(rows).encode()
        if check:
            run.require(raw == file.read_bytes(), "changed " + name)
        else:
            with file.open("xb") as f:
                f.write(raw)
    report.grid(metrics, show_all=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--collect", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.collect:
        collect(a.path, a.smoke)
    else:
        replay(a.path, a.check)
