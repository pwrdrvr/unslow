"""Fixed responses from Pingora. Randomize width, arm names and balanced orders."""

import argparse
import gzip
import json
from pathlib import Path

import orders
import report
import run
import screen
from proxy import trial

ARMS = {"T": ("T", True), "U": ("U", True), "S": ("T", False), "H": ("U", False)}
SEEDS = (261227811, 261227812)


def plan(seed, widths=(1, 4), blocks=8):
    for block in range(blocks):
        for width in orders.shuffle(widths, seed, "width", block):
            for position, name in enumerate(orders.order(ARMS, seed, block, "proxy", width)):
                yield dict(seed=seed, block=block, width=width, position=position, arm=name)


def collect(out, seed):
    binaries = {v: run.sha(trial.OUT / ("proxy-" + v)) for v in ("T", "U")}
    binaries["peer"] = run.sha(run.BIN)
    with out.open("x") as saved:
        for spec in plan(seed):
            label, pooled = ARMS[spec["arm"]]
            if spec["position"] == 0:
                print(seed, spec["block"], spec["width"], flush=True)
            row = trial.trial(label, pooled, list(range(spec["width"])), [4, 5], [6, 7], 20000)
            saved.write(json.dumps(dict(row, binaries=binaries, spec=spec), sort_keys=True) + "\n")
            saved.flush()
    for arm in ("T", "U"):
        run.require(binaries[arm] == run.sha(trial.OUT / ("proxy-" + arm)), "proxy changed")
    run.require(binaries["peer"] == run.sha(run.BIN), "peer changed")


def validate(row, spec, layout=None, jobs=20000, lanes=20):
    trial.validate(row)
    run.require(row["spec"] == spec, "order")
    width = spec["width"]
    engine, pooled = ARMS[spec["arm"]]
    run.require(row["engine"] == engine and row["pooled"] == pooled, "placement")
    if layout is None:
        layout = (list(range(width)), [4, 5], [6, 7])
    run.require((row["mask"], row["client"], row["origin"]) == layout, "CPU layout")
    run.require(row["jobs"] == jobs and row["lanes"] == lanes, "load")
    run.require(set(row["binaries"]) == {"T", "U", "peer"}, "binary identity")
    run.require(all(len(bytes.fromhex(v)) == 32 for v in row["binaries"].values()), "digest")
    run.require(row["binaries"]["T"] != row["binaries"]["U"], "identical executables")
    handle = "tokio::runtime::handle::Handle" if engine == "T" else "unslow::runtime::Handle"
    expected = [handle, "MultiThread", str(width)] if pooled else [handle, "CurrentThread", "1"]
    run.require(row["identity"] == ["engine", *expected], "actual runtime")


def read(root):
    rows = []
    for seed in SEEDS:
        with gzip.open(root / f"{seed}.jsonl.gz", "rt") as stream:
            for line, spec in zip(stream, plan(seed), strict=True):
                row = json.loads(line)
                validate(row, spec)
                rows.append(row)
    run.require(all(r["binaries"] == rows[0]["binaries"] for r in rows), "executables changed")
    return rows


def groups(rows):
    index = {
        (r["spec"]["seed"], r["spec"]["block"], r["spec"]["width"], r["spec"]["arm"]): r
        for r in rows
    }
    run.require(len(index) == len(rows), "duplicate")
    pairs = {}
    for seed in SEEDS:
        for width in (1, 4):
            for a, b in ("TU", "TS", "TH", "SH", "UH"):
                pairs[str(seed), str(width), a, b] = [
                    (index[seed, i, width, a], index[seed, i, width, b]) for i in range(8)
                ]
    return pairs


def replay(root, check):
    rows = read(root)
    metrics = list(report.paired(rows, grouping=groups))
    for name, data in (("pairs", metrics), ("screen", screen.evaluate(rows, grouping=groups))):
        path = root / (name + ".csv")
        generated = report.table(data).encode()
        if check:
            run.require(path.read_bytes() == generated, "replay")
        elif path.exists():
            run.require(path.read_bytes() == generated, "different existing result")
        else:
            with path.open("xb") as out:
                out.write(generated)
    report.grid(metrics, show_all=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("location", type=Path)
    p.add_argument("--seed", type=int, choices=SEEDS)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.seed:
        collect(a.location, a.seed)
    else:
        replay(a.location, a.check)
