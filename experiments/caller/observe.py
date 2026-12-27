#!/usr/bin/env python3
"""Separate pinned Linux replays for driver counters and syscall classification.

No timings from either instrumented replay enter run.py's results. Syscalls
cover the entire process, including initialization, warmup and shutdown.
"""
import argparse
from collections import Counter
import csv
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from run import arguments, decode, plan, require

WAIT = re.compile(r"^(epoll_(?:p?wait2?))\(")


def counts(lines):
    totals = Counter()
    for line in lines:
        if WAIT.match(line):
            totals["epoll"] += 1
            # Linux's epoll_wait timeout is argument 4. Ignore commas in
            # fd decorations, clock structs and readiness buffers.
            if line.startswith("epoll_wait("):
                match = re.search(r",\s*(-?\d+)\)\s+=", line)
                require(match, f"unparsed epoll timeout {line[:140]}")
                totals["epoll_zero"] += int(match[1] == "0")
            else:
                totals["epoll_alt"] += 1
        elif line.startswith("futex("):
            totals["futex"] += 1
            totals["futex_wake"] += int("FUTEX_WAKE" in line)
        elif line.startswith("write(") and "eventfd" in line.split(",", 1)[0]:
            totals["eventfd_write"] += 1
        elif line.startswith("sched_yield("):
            totals["yield"] += 1
    return totals


def trace(case, binary, cpu):
    with TemporaryDirectory() as d:
        prefix = Path(d) / "proc"
        cmd = ["strace", "-qq", "-ff", "-yy", "-o", str(prefix),
               "-e", "trace=epoll_wait,epoll_pwait,epoll_pwait2,futex,write,sched_yield",
               *arguments(case, binary, cpu)]
        out = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=150)
        decode(case, out.stdout)
        counters = Counter()
        for path in Path(d).glob("proc.*"):
            with path.open(errors="replace") as lines:
                counters.update(counts(lines))
        require(counters["epoll"] > 0, "empty driver trace")
        keys = "epoll epoll_zero epoll_alt futex futex_wake eventfd_write yield".split()
        return [counters[k] for k in keys]


def observe(case, binary, cpu):
    cmd = arguments(case, binary, cpu)
    out = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    row = decode(case, out.stdout)
    token, polls, parks, remote = out.stderr.strip().split(",")
    require(token == "driver", "driver diagnostics missing")
    unslow = row["polls"]
    empty = int(polls) - int(unslow) if case["engine"] == "unslow-ct" else ""
    return [int(polls), int(parks), int(remote), unslow, empty]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("trace", "driver", "wakes"))
    parser.add_argument("binary", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    args = parser.parse_args()
    tracing = args.mode == "trace"
    cpu = min(os.sched_getaffinity(0))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    if (args.mode == "wakes") != bool(args.candidate):
        parser.error("wakes needs BASE and CANDIDATE, other modes need only one binary")
    if args.mode == "wakes":
        writer.writerow("version clients epoll epoll_zero epoll_alt futex futex_wake eventfd_write yield".split())
        for case in plan("placement"):
            if (case["block"], case["affinity"], case["engine"]) != ("0", "pinned", "unslow-ct"):
                continue
            for tag, binary in (("base", args.binary), ("arm", args.candidate)):
                writer.writerow([tag, case["clients"], *trace(case, binary.resolve(), cpu)])
        return
    metrics = ("epoll epoll_zero epoll_alt futex futex_wake eventfd_write yield"
               if tracing else "stock_polls stock_parks stock_remote unslow_polls extra_polls")
    writer.writerow(["engine", "clients", "interval", *metrics.split()])
    for study in ("placement", "interval"):
        for case in plan(study):
            if case["block"] != "0" or case["affinity"] != "pinned":
                continue
            if study == "interval" and case["interval"] == "default":
                continue
            if tracing and case["clients"] != "32":
                continue
            if not tracing and case["engine"] in ("tokio", "unslow1"):
                continue
            numbers = (trace if tracing else observe)(case, args.binary.resolve(), cpu)
            writer.writerow([case["engine"], case["clients"], case["interval"], *numbers])
            sys.stdout.flush()


if __name__ == "__main__":
    main()
