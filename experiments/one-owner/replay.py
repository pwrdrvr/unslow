"""Replay the checked-in study, or collect the same trials in a new build directory."""

import argparse
from collections import Counter
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

import plans
import pools
from score import HERE, bench, binaries, load, report, table, validate
from inspect_linux import syscall_counts

WORK = ("jobs", "checksum", "spawns", "polls")
CALLS = ("futex", "sched_yield", "epoll_wait", "clock_gettime", "madvise")


def collect(folder, name, hashes):
    # Read file hashes outside the process accounting window.
    checked = set()
    for spec in plans.plan(name):
        command = plans.command(name, spec, folder)
        program = command[3]
        if program not in checked:
            bench.require(
                sha256(program.read_bytes()).hexdigest() == hashes[program.name], "binary"
            )
            checked.add(program)
        start = bench.host_ticks()
        result = subprocess.run(command, text=True, capture_output=True, check=True, timeout=90)
        counts = bench.host_delta(start, bench.host_ticks())
        bench.require(not result.stderr, "stderr")
        (row,) = csv.DictReader(result.stdout.splitlines())
        observed = {**spec, **row, **counts, "binary": hashes[program.name]}
        validate(name, spec, observed)
        yield observed
    for program in checked:
        bench.require(sha256(program.read_bytes()).hexdigest() == hashes[program.name], "changed")


def archive(folder, name, hashes):
    raw = folder / ("post.csv" if name == "post" else name + ".csv.gz")
    bench.require(not raw.exists(), f"refusing to replace {raw}")
    data = table(collect(folder, name, hashes))
    raw.write_bytes(data if name == "post" else gzip.compress(data, mtime=0))


def trace_plan(folder, group, rows):
    # Exact commands from the first untraced block. Never pool traced
    # timings with those used for CPU, throughput and latency.
    if group == "kernel":
        for r in rows["turn"]:
            if r["block"] != "0" or r["allowed"] != "1":
                continue
            if (r["arm"] == "owner-ct" and r["width"] == "32") or (
                r["arm"] == "separate" and r["width"] in ("1", "32")
            ):
                labels = (
                    "variant",
                    "arm",
                    "placement",
                    "allowed",
                    "width",
                    "waves",
                    "rounds",
                    "binary",
                )
                yield plans.command("turn", r, folder), {k: r[k] for k in labels + WORK}
        return
    for name in ("modes", "paired-requests"):
        for r in rows[name]:
            if r["block"] != "0" or r["width"] != "32" or r["allowed"] != "1":
                continue
            if name == "paired-requests" and r["engine"] == "repeat":
                continue
            command = plans.command(name, r, folder)
            keys = ("placement", "width", "waves", "rounds", *WORK, "binary")
            yield (
                command,
                dict(
                    exe=command[3].name, name=r.get("arm", r["engine"]), **{k: r[k] for k in keys}
                ),
            )


def trace(command, fields):
    bench.require(sha256(command[3].read_bytes()).hexdigest() == fields["binary"], "trace binary")
    with tempfile.TemporaryDirectory() as temp:
        log = Path(temp) / "calls"
        args = [*command[:3], "strace", "-f", "-qq", "-c", "-o", log, *command[3:]]
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=90)
        bench.require(not result.stderr, "stderr")
        (row,) = csv.DictReader(result.stdout.splitlines())
        bench.require(all(row[k] == fields[k] for k in WORK), "trace work")
        total, counts = syscall_counts(log.read_text())
        return dict(**fields, total=total, **{k: counts.get(k, 0) for k in CALLS})


def validate_traces(rows, commands):
    for row, (_, expected) in zip(rows, commands, strict=True):
        bench.require(expected.items() <= row.items(), "different traced workload")
        counts = [int(row[k]) for k in CALLS]
        bench.require(min(counts) >= 0 and sum(counts) < int(row["total"]), "syscall counts")


def outcomes(path):
    results = {}
    with gzip.open(path, "rt") as stream:
        for row in map(json.loads, stream):
            key = row["package"], row["target"]
            bench.require(
                key not in results and len(bytes.fromhex(row["binary_sha256"])) == 32, "test"
            )
            results[key] = row["cases"]
    bench.require(len(results) == 197 and sum(map(len, results.values())) == 1557, "case count")
    return results


def check_rebuild(folder):
    """Verify exactly the collected rows, reports and traces, then match both builds."""
    expected = {"pools.csv", "kernel.csv", "calls.csv"}
    for name in plans.LABELS:
        expected.add("post.csv" if name == "post" else name + ".csv.gz")
        expected.add(name + "-pairs.csv")
    for line in (folder / "checksums.sha256").read_text().splitlines():
        digest, filename = line.split()
        bench.require(filename in expected, "unexpected or repeated file")
        expected.remove(filename)
        bench.require(sha256((folder / filename).read_bytes()).hexdigest() == digest, filename)
    bench.require(not expected, "incomplete rebuild manifest")
    bench.require(binaries(folder) == binaries(HERE), "rebuild changed a binary")


def run(folder, measure=False, trace_calls=False):
    bench.require(not ((measure or trace_calls) and folder == HERE), "choose a new build directory")
    hashes = binaries(folder)
    saved = {}
    launches = jobs = 0
    for name in plans.LABELS:
        if measure:
            archive(folder, name, hashes)
        rows = load(folder, name, hashes)
        summary = table(report(name, rows))
        dest = folder / (name + "-pairs.csv")
        if measure:
            dest.write_bytes(summary)
        bench.require(summary == dest.read_bytes(), f"{name} paired results")
        saved[name] = rows
        launches += len(rows)
        jobs += sum(int(r["jobs"]) for r in rows)
        print(
            name,
            len(rows),
            "processes",
            sum(int(r["steal_ticks"]) for r in rows),
            "steal ticks of",
            sum(int(r["host_ticks"]) for r in rows),
            flush=True,
        )
    print(launches, "matched processes", jobs, "checked results")
    matrix = table(pools.compare(saved["pool"]))
    path = folder / "pools.csv"
    if measure:
        path.write_bytes(matrix)
    bench.require(matrix == path.read_bytes(), "pool classification")
    for name in ("calls", "kernel"):
        commands = list(trace_plan(folder, name, saved))
        dest = folder / (name + ".csv")
        if trace_calls:
            bench.require(not dest.exists(), "existing traces")
            dest.write_bytes(table(trace(cmd, fields) for cmd, fields in commands))
        if not measure or trace_calls:
            with dest.open() as stream:
                validate_traces(csv.DictReader(stream), commands)
            print(len(commands), "whole-process traces", name)
    if folder == HERE:
        tested = outcomes(HERE / "combined.jsonl.gz")
        prior = outcomes(HERE.parent / "roots/combined.jsonl.gz")
        bench.require(tested == prior, "changed test or result")
        print("Compatibility", Counter(r for program in tested.values() for r in program.values()))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "folder", type=Path, nargs="?", help="default verifies both builds and standalone"
    )
    p.add_argument("--measure", action="store_true", help="run the timing grid")
    p.add_argument("--trace", action="store_true", help="run 42 separate strace processes")
    args = p.parse_args()
    if args.folder is not None:
        run(args.folder.resolve(), args.measure, args.trace)
    elif args.measure or args.trace:
        p.error("collect new measurements in a fresh build directory")
    else:
        import native

        run(HERE)
        print("Clean rebuild")
        check_rebuild(HERE / "rebuild")
        run(HERE / "rebuild")
        native.verify(HERE / "native")
