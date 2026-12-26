#!/usr/bin/env python3
"""Inspect scheduler code generation or trace a separate replay of bench.py rows."""

import argparse
import csv
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ARGS = ("engine", "case", "budget", "jobs", "clients", "width", "rounds")
VERIFY = (*ARGS, "owners", "workers", "checksum")


def assembly(args):
    """Count static sites in named rustc functions, including cold paths."""
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["file", "method", "lock", "mem_xchg", "div", "calls", "symbol"])
    for path in args.files:
        found = False
        for symbol, body in re.findall(r"^(_[A-Za-z0-9_.$]+):\n(.*?)^\.Lfunc_end\d+:",
                                       path.read_text(), re.M | re.S):
            if "6unslow" not in symbol:
                continue
            method = re.search(r"(Core|Queue|Lane|Balancer)\d+([a-z_]+)", symbol)
            # Match an inherent method or a trait implementation at the
            # outer level. A closure's drop glue can contain the entire
            # scheduler method name as a nested path in the mangled name.
            if symbol.startswith(("_RNvM", "_RINvM")) and "9scheduler" in symbol and method:
                name = "::".join(method.groups())
            elif symbol.startswith(("_RNvX", "_RINvX")) and "8Runnable3run" in symbol:
                name = "Runnable::run"
            else:
                continue
            found = True
            # Default rustc x86 AT&T syntax. Only memory xchg is implicitly locked.
            counts = [len(re.findall(r"^[ \t]*" + pattern, body, re.M)) for pattern in
                      (r"lock\b", r"xchg[bwlq]?\s+.*\(", r"i?div[lq]\b", r"callq?\b")]
            writer.writerow([path.name, name, *counts, symbol])
        if not found:
            raise ValueError(f"no matching unslow functions in {path}")


def syscall_counts(summary):
    # strace -c defaults to %time, seconds, usecs/call, calls, [errors], name.
    counts = {}
    for line in summary.splitlines():
        fields = line.split()
        if fields and fields[0][0].isdigit():
            counts[fields[-1]] = int(fields[3])
    total = counts.pop("total")
    if not total or sum(counts.values()) != total:
        raise ValueError("invalid strace summary")
    return total, counts


def trace(args):
    seen, checksums = set(), {}
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["profile", *ARGS, "checksum", "total", "futex", "sched_yield",
                     "clock_gettime", "epoll_wait"])
    with args.timing.open() as data, tempfile.TemporaryDirectory() as tmp:
        summary = Path(tmp) / "calls"
        for row in csv.DictReader(data):
            command = tuple(row[k] for k in ARGS)
            workload = command[1:2] + command[3:]
            if checksums.setdefault(workload, row["checksum"]) != row["checksum"]:
                raise ValueError(f"unmatched timing checksum for {command}")
            if command in seen:
                continue
            seen.add(command)
            result = subprocess.run(
                ["strace", "-qq", "-f", "-c", "-o", summary, args.binary, *command],
                env={**os.environ, "LC_ALL": "C"}, text=True, stdout=subprocess.PIPE,
                check=True, timeout=180,
            )
            replay, = csv.DictReader(result.stdout.splitlines())
            for key in VERIFY:
                if replay[key] != row[key]:
                    raise ValueError(f"unmatched {key} for {command}")
            total, counts = syscall_counts(summary.read_text())
            writer.writerow([row["profile"], *command, replay["checksum"], total,
                             counts.get("futex", 0), counts.get("sched_yield", 0),
                             counts.get("clock_gettime", 0), counts.get("epoll_wait", 0)])
            sys.stdout.flush()
    if not seen:
        raise ValueError("empty timing CSV")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    asm = commands.add_parser("asm", help="count static sites in x86-64 rustc --emit=asm files")
    asm.add_argument("files", nargs="+", type=Path)
    asm.set_defaults(run=assembly)
    replay = commands.add_parser("trace", help="count whole-process syscalls once per configuration")
    replay.add_argument("timing", type=Path, help="CSV from scripts/bench.py")
    replay.add_argument("--binary", default="target/release/examples/compare")
    replay.set_defaults(run=trace)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
