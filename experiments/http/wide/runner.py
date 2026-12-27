"""Run one 32-vCPU panel or check its complete uncompressed JSONL before export."""

import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import run
from proxy import trial, matrix
from wide import plan

PROJECT = run.HERE.parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
import bench  # noqa: E402

COMPARE = PROJECT / "target/release/examples/compare"
OHA = run.HERE / "target/oha"


def identities(stage, arch):
    if stage == "jobs":
        return {"compare": run.sha(COMPARE)}
    if stage == "proxy":
        return dict(
            peer=run.sha(run.BIN),
            T=run.sha(trial.OUT / "proxy-T"),
            U=run.sha(trial.OUT / "proxy-U"),
        )
    result = {"application": run.sha(run.BIN)}
    if stage == "traffic":
        result["oha"] = run.sha(OHA)
        run.require(result["oha"] == plan.OHA[arch], "wrong oha executable")
    return result


def job(spec, masks):
    cmd = run.bound(
        masks["all"],
        [
            COMPARE,
            spec["engine"],
            bench.PROFILES[spec["case"]][0],
            32,
            *bench.PROFILES[spec["case"]][1:],
        ],
    )
    t0, s0 = run.ticks()
    r = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)
    t1, s1 = run.ticks()
    (result,) = csv.DictReader(r.stdout.splitlines())
    return dict(measurement=result, ticks=t1 - t0, steal=s1 - s0, masks=masks)


def measure(spec, groups, temp):
    masks = plan.masks(groups, spec["panel"])
    if spec["stage"] == "jobs":
        return job(spec, masks)
    if spec["stage"] == "proxy":
        return trial.trial(
            *matrix.ARMS[spec["arm"]],
            masks["server"],
            masks["client"],
            masks["prices"],
            spec["jobs"],
            spec["lanes"],
        )
    return run.launch(run.BIN, OHA, temp, spec, masks=masks)


def validate(row, spec):
    run.require(row["spec"] == spec, "wrong plan, order or missing run")
    meta = row["machine"]
    run.require(meta["arch"] in plan.OHA, "architecture")
    masks = plan.masks(meta["cores"], spec["panel"])
    stage = spec["stage"]
    binaries = row["binaries"]
    run.require(all(len(bytes.fromhex(x)) == 32 for x in binaries.values()), "binary hash")
    run.require(
        0 <= row["steal"] <= row["ticks"] and (spec["smoke"] or row["ticks"] > 0), "host usage"
    )
    if stage == "jobs":
        run.require(set(binaries) == {"compare"} and row["masks"] == masks, "benchmark identity")
        profile = spec["case"]
        m = row["measurement"]
        bench.validate_row(m, profile, 32, spec["engine"], bench.PROFILES[profile][1])
        run.require(int(m["switches"]) == int(m["voluntary"]) + int(m["involuntary"]), "switches")
    elif stage == "proxy":
        matrix.validate(
            row,
            spec,
            tuple(masks[k] for k in ("server", "client", "prices")),
            spec["jobs"],
            spec["lanes"],
        )
    else:
        if stage == "traffic":
            run.require(binaries["oha"] == plan.OHA[meta["arch"]], "oha identity")
        run.require("application" in binaries and "p999_ns" in row["load"], "executable or latency")
        run.validate(row, spec, masks=masks)


def read(stream, stage, seed, smoke=False):
    rows = []
    for line, spec in zip(stream, plan.cases(stage, seed, smoke), strict=True):
        row = json.loads(line)
        validate(row, spec)
        if rows:
            run.require(
                row["machine"] == rows[0]["machine"] and row["binaries"] == rows[0]["binaries"],
                "host or binary changed",
            )
        rows.append(row)
    return rows


def collect(path, stage, seed, smoke):
    meta = plan.machine()
    binaries = identities(stage, meta["arch"])
    with path.open("x") as stream, tempfile.TemporaryDirectory() as temp:
        for spec in plan.cases(stage, seed, smoke):
            if spec["position"] == 0:
                print(
                    time.strftime("%H:%M:%S", time.gmtime()),
                    spec["block"],
                    spec["panel"],
                    spec["case"],
                    flush=True,
                )
            row = dict(
                measure(spec, meta["cores"], Path(temp)), spec=spec, binaries=binaries, machine=meta
            )
            validate(row, spec)
            stream.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            stream.flush()
    run.require(
        identities(stage, meta["arch"]) == binaries and plan.machine() == meta,
        "machine or program changed",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=plan.PANELS)
    p.add_argument("seed", type=int, choices=plan.SEEDS)
    p.add_argument("path", type=Path)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    if not args.check:
        collect(args.path, args.stage, args.seed, args.smoke)
    with args.path.open() as stream:
        data = read(stream, args.stage, args.seed, args.smoke)
    print(args.stage, args.seed, len(data), "verified launches")
