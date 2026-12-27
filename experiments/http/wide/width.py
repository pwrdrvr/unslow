"""Change server pool width at fixed affinity. Keep client and catalog untouched."""

import gzip
import json
from collections import defaultdict
from pathlib import Path
import tempfile
import argparse

import orders
import report
import run
import screen
from wide import plan, runner, placement, effects

SEEDS = (261227329, 261227330)
WIDTHS = {"oha32": (4, 8, 16, 32), "split": (4, 16)}


def cases():
    for seed in SEEDS:
        for block in range(8):
            for panel in orders.shuffle(WIDTHS, seed, block, "panels"):
                names = [engine + str(n) for n in WIDTHS[panel] for engine in ("T", "U")]
                echo = panel == "oha32"
                for pos, arm in enumerate(orders.order(names, seed, block, panel)):
                    yield dict(
                        seed=seed,
                        stage="traffic" if echo else "server",
                        panel=panel,
                        case="echo" if echo else "fork",
                        block=block,
                        position=pos,
                        arm=arm,
                        smoke=False,
                        server=plan.ENGINES[arm[0]],
                        client="oha" if echo else "tokio",
                        route="echo" if echo else "fork",
                        size=65536 if echo else 0,
                        lanes=128,
                        jobs=65536 if echo else 131072,
                        qps=0,
                        workers=int(arm[1:]),
                    )


def collect(path, *, schedule=cases):
    meta = plan.machine()
    programs = {stage: runner.identities(stage, meta["arch"]) for stage in ("traffic", "server")}
    with path.open("x") as out, tempfile.TemporaryDirectory() as tmp:
        for spec in schedule():
            layout = plan.masks(meta["cores"], spec["panel"])
            data = run.launch(
                run.BIN, runner.OHA, Path(tmp), spec, masks=layout, server_workers=spec["workers"]
            )
            row = dict(data, spec=spec, machine=meta, binaries=programs[spec["stage"]])
            out.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            out.flush()
            runner.validate(row, spec)
    run.require(
        all(runner.identities(s, meta["arch"]) == v for s, v in programs.items()), "changed binary"
    )


def contrasts(p, layout):
    if layout:
        return (("T", "U"), ("T", "H"), ("T", "S"), ("S", "H"), ("U", "H"), ("U", "S"))
    widths = WIDTHS[p]
    return [(f"T{n}", f"U{n}") for n in widths] + [
        (f"{a}{n}", f"{b}{widths[-1]}") for n in widths[:-1] for a, b in ("TU", "TT", "UU")
    ]


def grouped(rows):
    index = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        k = s["seed"], s["panel"], s["block"]
        run.require(s["arm"] not in index[k], "duplicate")
        index[k][s["arm"]] = r
    groups = defaultdict(list)
    for (seed, p, _), arms in sorted(index.items()):
        layout = seed in placement.SEEDS
        for a, b in contrasts(p, layout):
            groups[str(seed), placement.PANELS[p], a, b].append((arms[a], arms[b]))
    return groups


def read(f, source):
    rows = []
    hashes = {}
    for line, spec in zip(f, source, strict=True):
        row = json.loads(line)
        runner.validate(row, spec)
        if rows:
            run.require(rows[0]["machine"] == row["machine"], "host changed")
        for name, digest in row["binaries"].items():
            run.require(hashes.setdefault(name, digest) == digest, "executables changed")
        rows.append(row)
    return rows


def output(root, layouts, check):
    name = "placement" if layouts else "width"
    with gzip.open(root / (name + ".jsonl.gz"), "rt") as f:
        rows = read(f, placement.cases() if layouts else cases())
    metrics = list(report.paired(rows, grouping=grouped))
    for key, series in (
        ("pairs", metrics),
        ("screen", screen.evaluate(rows, grouping=grouped)),
        ("orders", effects.sensitivity(grouped(rows))),
    ):
        path = root / (name + "-" + key + ".csv.gz")
        body = report.table(series).encode()
        if check:
            run.require(gzip.decompress(path.read_bytes()) == body, "report differs")
        else:
            with path.open("xb") as out:
                out.write(gzip.compress(body, mtime=0))
    print(len(rows), "trials", sum(r["load"]["jobs"] for r in rows), "replies")
    report.grid(metrics, show_all=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--placement", action="store_true")
    p.add_argument("--collect", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.collect:
        (placement.collect if a.placement else collect)(a.path)
    else:
        output(a.path, a.placement, a.check)
