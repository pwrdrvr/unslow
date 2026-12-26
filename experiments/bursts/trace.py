#!/usr/bin/env python3
"""Recheck one matched subset under strace without using traced timings."""
import csv
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import run
import inspect_linux


def traces(path, study=run.ORIGINAL, profiles=None):
    data = json.loads(path.with_suffix(".json").read_text())
    if profiles is None:
        profiles = {"heavy32", "tiny32", "heavy49", "heavy128", "skew"}
    if not profiles <= set(study.profiles):
        raise ValueError("unknown replay profile")
    with path.open() as f:
        rows = list(csv.DictReader(f))
    list(run.summarize(rows, study))
    directory = run.ROOT / "target" / "bursts" / path.stem
    for version in study.versions:
        app = run.binary(directory, version, "compare")
        if hashlib.sha256(app.read_bytes()).hexdigest() != data["binaries"][version + "/compare"]:
            raise ValueError("binary changed since measurement")
        subset = directory / (version + ".csv")
        with subset.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            for row in rows:
                if (row["profile"] in profiles
                        and row["budget"] == "8" and row["trial"] == "1"
                        and row["arm"] in ({version, "tokio"} if version == "before" else {version})):
                    writer.writerow(row)
        from contextlib import redirect_stdout
        with path.with_name(path.stem + "-" + version + "-calls.csv").open("x") as out:
            with redirect_stdout(out):
                inspect_linux.trace(SimpleNamespace(timing=subset, binary=app))


if __name__ == "__main__":
    traces(Path(sys.argv[1]))
