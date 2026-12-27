"""Analyze the separately scheduled long echo follow-up, keeping both seeds distinct."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path

import report
import run
import screen
from wide import effects, long_echo, runner, plan


def grouping(rows):
    pairs = defaultdict(dict)
    for row in rows:
        s = row["spec"]
        pairs[s["seed"], s["block"]][s["arm"]] = row
    return {
        (str(seed), "echo", "T", "U"): [
            (pairs[seed, i]["T"], pairs[seed, i]["U"]) for i in range(8)
        ]
        for seed in long_echo.SEEDS
    }


def verify(root):
    with gzip.open(root / f"traffic-{plan.SEEDS[0]}.jsonl.gz", "rt") as primary:
        first = json.loads(next(primary))
    with gzip.open(root / "long.jsonl.gz", "rt") as f:
        rows = []
        for line, s in zip(f, long_echo.cases(), strict=True):
            row = json.loads(line)
            runner.validate(row, s)
            for k in ("binaries", "machine"):
                run.require(row[k] == first[k], k)
            rows.append(row)
    return rows


def output(root, check):
    rows = verify(root)
    results = list(report.paired(rows, grouping=grouping))
    report.grid(results, show_all=True)
    for name, sample in (
        ("pairs", results),
        ("screen", screen.evaluate(rows, grouping=grouping)),
        ("orders", effects.sensitivity(grouping(rows))),
    ):
        data = report.table(sample)
        path = root / ("long-" + name + ".csv")
        if check:
            run.require(data.encode() == path.read_bytes(), "long echo " + name)
        else:
            with path.open("x") as out:
                out.write(data)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    output(args.folder, args.check)
