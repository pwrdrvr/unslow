"""Compare oha schedulers against a single unchanged Tokio HTTP server."""

import argparse
from collections import defaultdict
import gzip
import json
import os
from pathlib import Path
import tempfile

from oha import build
import report
import run
import screen

POOLS = ("T", "U", "T3", "U3")
MODES = {"client-3": POOLS, "client-1": ("T1", "U1"), "client-paced": ("T3", "U3")}


def plan(panel, blocks, smoke=False):
    for block in range(blocks):
        cases = list(run.CASES)
        if panel == "client-paced":
            cases = ["echo", "upload", "quote", "fork"]
        for name in cases[block % len(cases) :] + cases[: block % len(cases)]:
            route, size, jobs, lanes = run.CASES[name]
            variants = MODES[panel]
            order = (
                run.ORDERS[block % 4]
                if len(variants) == 4
                else ((0, 1) if (block + cases.index(name)) % 2 == 0 else (1, 0))
            )
            if panel == "client-paced":
                jobs = 16384
            if smoke:
                jobs, lanes = 64, 4
            for position, index in enumerate(order):
                yield dict(
                    panel=panel,
                    case=name,
                    block=block,
                    position=position,
                    server="tokio",
                    client="oha",
                    variant=variants[index],
                    route=route,
                    size=size,
                    jobs=jobs,
                    lanes=lanes,
                    qps=25000 if panel == "client-paced" else 0,
                )


def identities(root):
    data = json.loads((root / "identity.json").read_text())
    arms = data["arms"]
    run.require(set(arms) == set(build.VARIANTS), "incomplete identity controls")
    for name, arm in arms.items():
        expected = 1 if name.endswith("1") else (12 if name == "U" else 3)
        runtime, count, child = arm["identity"]
        run.require(int(count) == expected, "worker count")
        owner = name.startswith("U")
        tag = "unslow" if owner else "tokio"
        run.require(
            runtime.startswith(tag + "::") and child == str(owner).lower(), "scheduler identity"
        )
        run.require(arm["entry"] == build.ATTRS[name[1:]], "entry macro")
        run.require(arm["main"] == arms["T" + name[1:]]["main"], "mismatched client source")
        run.require(arm["lock"] == run.sha(build.HERE / (tag + ".lock")), "lock identity")
    run.require(arms["T"]["main"] == data["original"]["src/main.rs"], "changed original main")
    return arms


def matching(variants, root):
    for name, arm in variants.items():
        run.require(run.sha(root / ("oha-" + name)) == arm["binary"], name)


def collect(panel, output, blocks, smoke):
    run.require(set(range(8)) <= os.sched_getaffinity(0), "need Linux CPUs 0-7")
    book = identities(build.OUT)
    matching(book, build.OUT)
    program = run.sha(run.BIN)
    with output.open("x") as out, tempfile.TemporaryDirectory() as root:
        for spec in plan(panel, blocks, smoke):
            name = spec["variant"]
            if spec["position"] == 0:
                print(panel, spec["block"], spec["case"], flush=True)
            oha = build.OUT / ("oha-" + name)
            row = run.launch(run.BIN, oha, Path(root), spec)
            run.validate(row, spec)
            out.write(
                json.dumps(
                    dict(
                        row,
                        smoke=smoke,
                        binaries={"application": program, "oha": book[name]["binary"]},
                    ),
                    sort_keys=True,
                )
                + "\n"
            )
            out.flush()
    run.require(program == run.sha(run.BIN), "server changed")
    matching(book, build.OUT)


def read(root, panel, blocks=8):
    book = identities(root)
    rows = []
    with gzip.open(root / (panel + ".rows.gz"), "rt") as src:
        for line, spec in zip(src, plan(panel, blocks), strict=True):
            row = json.loads(line)
            run.validate(row, spec)
            run.require(row["smoke"] is False, "shortened run")
            run.require(row["binaries"]["oha"] == book[spec["variant"]]["binary"], "client hash")
            rows.append(row)
    return rows


def groups(rows):
    grouped = defaultdict(dict)
    pairs = defaultdict(list)
    for row in rows:
        s = row["spec"]
        key = s["panel"], s["case"], s["block"]
        v = s["variant"]
        run.require(v not in grouped[key], "duplicate")
        grouped[key][v] = row
    for (panel, case, _), arms in sorted(grouped.items()):
        contrasts = (
            (("T", "U"), ("T3", "U3"), ("T", "T3"), ("U", "U3"))
            if panel == "client-3"
            else (MODES[panel],)
        )
        for a, b in contrasts:
            pairs[panel, case, a, b].append((arms[a], arms[b]))
    return pairs


def compare(root, blocks, check):
    rows = [row for panel in MODES for row in read(root, panel, blocks)]
    run.require(len({r["binaries"]["application"] for r in rows}) == 1, "server hash")
    print(len(rows), "runs", sum(r["load"]["jobs"] for r in rows), "HTTP responses")
    data = list(report.paired(rows, blocks, grouping=groups))
    for name, metrics in (
        ("pairs", data),
        ("screen", screen.evaluate(rows, blocks, grouping=groups)),
    ):
        path = root / (name + ".csv")
        text = report.table(metrics)
        if check:
            run.require(path.read_bytes() == text.encode(), "differences in " + path.name)
        else:
            with path.open("x") as out:
                out.write(text)
    report.grid(data, show_all=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("panel", choices=(*MODES, "replay"))
    p.add_argument("out", type=Path)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--blocks", type=int, default=8)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.panel == "replay":
        compare(a.out, a.blocks, a.check)
    else:
        collect(a.panel, a.out, a.blocks, a.smoke)
