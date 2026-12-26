#!/usr/bin/env python3
"""Measure a builder option in one binary, plus a separate timer control."""
import argparse
from collections import defaultdict
import csv
from hashlib import sha256
from itertools import product, zip_longest
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import tempfile

from echo import ROOT, HERE, bench
import inspect_linux

REV = "5c75e81c5bff8db3cb44f91d663d9fb0dc3fe57a"
ARMS = ("off", "on", "stock")
CLIENTS = (1, 8, 16, 23, 24, 25, 32, 64)


def build(work):
    work.mkdir(parents=True)
    source = subprocess.check_output(["git", "archive", REV, "src", "examples", "README.md",
                                      "Cargo.toml", "Cargo.lock"], cwd=ROOT)
    subprocess.run(["tar", "-x"], input=source, cwd=work, check=True)
    examples = work / "examples"
    original = (examples / "compare.rs").read_text()
    # Read the switch once in the builder. The timed async body is unchanged.
    new = original.replace(".busy_target(100 / factor);",
                           '.busy_target(100 / factor).io_batching(std::env::var("BATCH").unwrap() == "on");')
    # Add a counter from the existing out-of-window metrics snapshots.
    new = new.replace("mach_calls,unix_calls\"", 'mach_calls,unix_calls,io_waits"')
    new = new.replace("cpu.unix_calls.map(|x| x.to_string()).unwrap_or_default(),",
                      "cpu.unix_calls.map(|x| x.to_string()).unwrap_or_default(),delta(|m| m.io_waits),")
    for marker in (".io_batching(", ",io_waits", "delta(|m| m.io_waits)"):
        bench.require(new.count(marker) == 1, "unrecognized compare source")
    (examples / "options.rs").write_text(new)
    for name in ("timers.rs", "timer_body.rs"):
        shutil.copyfile(HERE / name, examples / name)
    env = dict(os.environ, CARGO_TARGET_DIR=str(work / "target"))
    subprocess.run(["cargo", "build", "--release", "--features", "tokio", "--locked",
                    "--example", "options", "--example", "timers"], cwd=work, env=env, check=True)
    apps = [work / "target/release/examples" / app for app in ("options", "timers")]
    sources = [examples / name for name in ("options.rs", "timers.rs", "timer_body.rs",
                                             "shared/work.rs", "shared/usage.rs")]
    return dict(revision=REV, allowed=sorted(os.sched_getaffinity(0)),
                rustc=subprocess.check_output(["rustc", "-Vv"], text=True).strip(),
                hashes={str(x.relative_to(work)): sha256(x.read_bytes()).hexdigest()
                        for x in apps + sources})


def plan(which):
    widths = (32,) if which == "timers" else CLIENTS
    for trial, pool, clients in product(range(6), ("unslow1", "unslow4"), widths):
        for pos, k in enumerate(bench.engine_order(trial), 1):
            arm = ARMS[bench.ENGINES.index(k)]
            yield dict(trial=trial+1, position=pos, pool=pool, clients=clients,
                       arm=arm, engine="tokio" if arm == "stock" else pool)


def check(row, item, kind, mask):
    for k, v in {**item, "mask": mask}.items():
        bench.require(row[k] == str(v), f"wrong {k} for {item}")
    count = int(row["io_waits"] or 0)
    bench.require(count >= 0 and (item["arm"] == "on" or count == 0), "unexpected wait")
    if kind == "timers":
        bench.require(int(row["jobs"]) >= 32 and int(row["samples"]) == 150, "incomplete load")
        lags = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
        bench.require(lags == sorted(lags) and min(lags) >= 0, "bad timer percentiles")
    else:
        bench.validate_row(row, "echo", 1, item["engine"], 16384,
                           profiles={"echo": ("echo", 16384, item["clients"], 1, 32)})
        if count:
            bench.require(count <= int(row["polls"]) + 1, "duplicate driver wait")


def data_path(out, kind, mask):
    return out.with_name(out.stem + "-" + kind + "-" + mask + ".csv")


def command(work, meta, kind, mask, item):
    exe = work / "target/release/examples" / kind
    args = [exe, item["engine"]]
    if kind == "options":
        args += ["echo", 1, 16384, item["clients"], 1, 32]
    if mask == "pin":
        args = ["taskset", "-c", meta["allowed"][0], *args]
    return list(map(str, args))


def collect(work, meta, out, kind, mask):
    with data_path(out, kind, mask).open("x", newline="") as f:
        writer = None
        for item in plan(kind):
            cmd = command(work, meta, kind, mask, item)
            start = bench.host_ticks()
            output = subprocess.check_output(cmd, env=dict(os.environ, BATCH=item["arm"]),
                                             timeout=20, text=True)
            ticks = bench.host_delta(start, bench.host_ticks())
            row, = csv.DictReader(output.splitlines())
            row.update(ticks, mask=mask)
            row.update({k: str(v) for k, v in item.items() if k not in row})
            check(row, item, kind, mask)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def read(out, kind, mask):
    groups = defaultdict(lambda: defaultdict(list))
    with data_path(out, kind, mask).open(newline="") as f:
        for row, item in zip_longest(csv.DictReader(f), plan(kind)):
            bench.require(row is not None and item is not None, "missing or extra cells")
            check(row, item, kind, mask)
            groups[item["pool"], item["clients"]][item["arm"]].append(row)
    return groups


def traces(work, meta, out):
    # Whole-process replays are never used for timing.
    names = ("futex", "sched_yield", "epoll_wait", "epoll_pwait", "recvfrom", "sendto")
    with tempfile.TemporaryDirectory() as tmp, out.with_name(out.stem+"-calls.csv").open("x") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["mask", "pool", "arm", "jobs", "checksum", "total", *names])
        for mask in ("pin", "open"):
            groups = read(out, "options", mask)
            for item in plan("options"):
                if item["clients"] != 32 or item["pool"] != "unslow1" or item["trial"] != 1:
                    continue
                cmd = command(work, meta, "options", mask, item)
                log = Path(tmp)/"trace.log"
                at = cmd.index(str(work / "target/release/examples/options"))
                cmd[at:at] = ["strace", "-f", "-qq", "-c", "-o", str(log)]
                output = subprocess.check_output(cmd, text=True, timeout=90,
                                                 env=dict(os.environ, LC_ALL="C", BATCH=item["arm"]))
                row, = csv.DictReader(output.splitlines())
                original = groups["unslow1", 32][item["arm"]][0]
                for k in inspect_linux.VERIFY:
                    bench.require(row[k] == original[k], f"traced workload changed {k}")
                total, counts = inspect_linux.syscall_counts(log.read_text())
                writer.writerow([mask, "unslow1", item["arm"], row["jobs"], row["checksum"],
                                 total, *(counts.get(k, 0) for k in names)])
                f.flush()


def summary(out):
    meta = json.loads(out.read_text())
    bench.require(meta["revision"] == REV, "wrong revision")
    print("# One owner with batching off and on\n")
    print("All triples read **off / on / stock**. Medians use six processes. "
          "Stock uses one worker for both series. [Details](README.md).\n")
    for kind in ("options", "timers"):
        for mask in ("pin", "open"):
            path = data_path(out, kind, mask)
            print(f"## {kind.title()} with {mask} placement\n")
            print(f"[Raw trials]({path.name})\n")
            if kind == "options":
                print("| Pool | Clients | CPU ns/job | System ns/job | Thousand jobs/s | "
                      "Switches | p99 µs | p99.9 µs | Driver waits on |")
                fields = [("cpu_ns_job", 1, 0), ("sys_us", 16.384, 0), ("jobs_sec", 1e3, 1),
                          ("switches", 1, 0), ("p99_ns", 1e3, 1), ("p999_ns", 1e3, 1)]
            else:
                print("| Pool | Clients | Responses | p50 µs | p95 µs | p99 µs | Max µs | Driver waits on |")
                fields = [("jobs", 1, 0)] + [(k, 1e3, 1) for k in
                                              ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
            print("| --- |" + " ---: |" * (len(fields) + 2))
            for (pool, n), data in read(out, kind, mask).items():
                cells = []
                for field, scale, places in fields:
                    values = [median(float(r[field]) for r in data[a])/scale for a in ARMS]
                    cells.append(" / ".join(f"{x:.{places}f}" for x in values))
                waits = median(int(r["io_waits"]) for r in data["on"])
                print(f"| U{pool[-1]} | {n} | " + " | ".join(cells) + f" | {waits:g} |")
            if kind != "timers" or mask != "open":
                print()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("manifest", type=Path)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", action="store_true")
    mode.add_argument("--summary", action="store_true")
    mode.add_argument("--trace", action="store_true")
    mode.add_argument("--run", nargs=2, metavar=("options|timers", "pin|open"))
    args = cli.parse_args()
    out = args.manifest
    work = ROOT / "target/echo" / out.stem
    if args.summary:
        summary(out)
    elif args.build:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("x") as f:
            f.write(json.dumps(build(work), indent=2, sort_keys=True) + "\n")
    else:
        meta = json.loads(out.read_text())
        bench.require(meta["revision"] == REV and sorted(os.sched_getaffinity(0)) == meta["allowed"],
                      "different revision or CPU mask")
        for k, v in meta["hashes"].items():
            bench.require(sha256((work / k).read_bytes()).hexdigest() == v, "binary or input changed")
        if args.trace:
            traces(work, meta, out)
        else:
            kind, mask = args.run
            if kind not in ("options", "timers") or mask not in ("pin", "open"):
                cli.error("invalid run selection")
            collect(work, meta, out, kind, mask)
