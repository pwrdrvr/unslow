#!/usr/bin/env python3
"""Emit a Markdown report with medians and paired directions for a complete run."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

import run
from results import classify


def read(path, study=run.ORIGINAL):
    manifest = json.loads(path.with_suffix(".json").read_text())
    run.bench.require(manifest["revisions"] == study.versions, "wrong revisions")
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    med = {(r["profile"], r["budget"], r["pool"], r["arm"]): r
           for r in run.summarize(rows, study)}
    raw = defaultdict(dict)
    for r in rows:
        key = r["profile"], int(r["budget"]), r["pool"], r["trial"]
        raw[key][r["arm"]] = r
    return manifest, med, raw


def contrast(values, reference):
    fields = ("jobs_sec", "cpu_ns_job", "p99_ns", "p999_ns")
    return {k + "_ratio": values["after"][k] / values[reference][k] for k in fields}


def paired(raw, key, ref):
    counts = Counter()
    for trial in range(1, run.TRIALS + 1):
        group = raw[(*key, str(trial))]
        faster = int(group["after"]["wall_ns"]) < int(group[ref]["wall_ns"])
        cheaper = float(group["after"]["cpu_ns_job"]) < float(group[ref]["cpu_ns_job"])
        counts.update({"rate": faster, "cpu": cheaper, "both": faster and cheaper})
    return counts


def report(path, study=run.ORIGINAL):
    manifest, med, raw = read(path, study)
    print(f"# {manifest['system']} on {manifest['machine']}\n")
    print(f"[Raw trials]({path.name}) and [input and binary hashes]({path.stem}.json). "
          "The CPU budget is the same in each triple. U1 and U4 identify the "
          "Unslow configurations. Tokio uses one worker per budget unit in both. "
          "See [method and caveats](README.md).")
    refs = ("before", "tokio")
    counts = defaultdict(Counter)
    for pool in ("unslow1", "unslow4"):
        print(f"\n## U{pool[-1]}\n")
        print("Values read **before / after / Tokio**. Each is a median of six "
              "fresh processes, including medians of per-process tails. "
              "The final two columns count same-trial comparisons where after "
              "both ran faster and consumed less process CPU. These counts "
              "use strict inequalities without a margin or latency condition.\n")
        print("| Case | Budget | CPU ns/job | Thousands of jobs/s | p99 µs | p99.9 µs "
              "| Both vs before | Both vs Tokio |")
        print("| --- |" + " ---: |" * 7)
        for key in run.settings(study):
            name, budget, p = key
            if p != pool:
                continue
            values = {a: med[(*key, a)] for a in run.ARMS}
            cells = []
            for field, scale, places in (("cpu_ns_job", 1, 0), ("jobs_sec", 1e3, 1),
                                         ("p99_ns", 1e3, 1), ("p999_ns", 1e3, 1)):
                cells.append(" / ".join(f"{v[field] / scale:.{places}f}" for v in values.values()))
            for ref in refs:
                cells.append(f"{paired(raw, key, ref)['both']}/{run.TRIALS}")
                counts[pool, ref][classify(contrast(values, ref))] += 1
            print(f"| {name} | {budget} | " + " | ".join(cells) + " |")
        print("\n### Process and scheduler counters\n")
        print("System time per job, mean CPU occupancy and switch counts use "
              "the same triple order. Actual cross-worker dequeues and transfer "
              "batches read **before / after**. Each count covers the measured work.\n")
        print("| Case | Budget | System ns/job | CPU equivalents | Switches | Moves | Batches |")
        print("| --- |" + " ---: |" * 6)
        for name, budget, p in run.settings(study):
            if p != pool:
                continue
            jobs = study.profiles[name][1]
            cells = []
            for field, scale, places in (("sys_us", jobs / 1e3, 1), ("cores", 1, 2),
                                         ("switches", 1, 1), ("moves", 1, 1), ("batches", 1, 1)):
                arms = run.ARMS[:2] if field in ("moves", "batches") else run.ARMS
                cells.append(" / ".join(
                    f"{med[name, budget, pool, a][field] / scale:.{places}f}" for a in arms))
            print(f"| {name} | {budget} | " + " | ".join(cells) + " |")
    print("\n## Descriptive screen\n")
    print("A loss takes precedence when process CPU rises over 5%, throughput drops "
          "over 5%, p99 rises over 5% or p99.9 rises over 10%. A win requires at "
          "least 5% less CPU and 5% more throughput. All other results include "
          "small changes and partial wins. This applies to ratios of unrounded "
          "medians, separately from the paired counts above.\n")
    for (pool, ref), tally in counts.items():
        noun = "win" if tally["win"] == 1 else "wins"
        print(f"- U{pool[-1]} against {'Tokio' if ref == 'tokio' else 'before'} "
              f"had {tally['win']} {noun}, {tally['loss']} losses and {tally['other']} other results.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    report(parser.parse_args().csv)
