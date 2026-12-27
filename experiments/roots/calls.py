"""Count system calls on separate replays, discarding all traced timings."""
import argparse
import csv
import gzip
from hashlib import sha256
from itertools import product
import os
from pathlib import Path
import subprocess
import tempfile

from compare_roots import ARMS, env, table, validate
from inspect_linux import ARGS, VERIFY, syscall_counts


def trace(root, rows):
    selected = {(r["profile"], r["arm"]): r for r in rows if r["block"] == "0"
                and r["budget"] == "4" and r["pool"] == "1"}
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "syscalls"
        for name, arm in product(("light24", "middle24", "inject"), ("stock", *ARMS)):
            row = selected[name, arm]
            executable = root / ("reference" if arm == "stock" else "root_compare")
            if sha256(executable.read_bytes()).hexdigest() != row["binary"]:
                raise ValueError("executable changed")
            flags = env(arm) if arm in ARMS else os.environ.copy()
            flags["LC_ALL"] = "C"
            result = subprocess.run(["strace", "-qq", "-f", "-c", "-o", log,
                                     executable, *(row[k] for k in ARGS)],
                                    env=flags, text=True, capture_output=True,
                                    check=True, timeout=180)
            if result.stderr:
                raise ValueError(result.stderr)
            repeat, = csv.DictReader(result.stdout.splitlines())
            if any(row[k] != repeat[k] for k in (*VERIFY, "spawns")):
                raise ValueError("different work in traced replay")
            total, counts = syscall_counts(log.read_text())
            data = {k: repeat[k] for k in (*VERIFY, "spawns")}
            yield dict(profile=name, arm=arm, binary=row["binary"], **data, total=total,
                       **{k: counts.get(k, 0) for k in
                          ("futex", "sched_yield", "epoll_wait", "clock_gettime", "mmap", "madvise")})


def check(root, rows):
    expected = {(r["profile"], r["arm"]): r for r in rows
                if r["block"] == "0" and r["budget"] == "4" and r["pool"] == "1"}
    order = product(("light24", "middle24", "inject"), ("stock", *ARMS))
    with (root/"calls.csv").open() as fh:
        for r, key in zip(csv.DictReader(fh), order, strict=True):
            original = expected[key]
            for k in ("profile", "arm", "binary", *VERIFY, "spawns"):
                if original[k] != r[k]:
                    raise ValueError("different work")
            if int(r["total"]) <= int(r["futex"]) or int(r["futex"]) < 0:
                raise ValueError("invalid syscall counts")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--trace", action="store_true")
    args = p.parse_args()
    with gzip.open(args.root / "roots.csv.gz", "rt") as f:
        raw = list(csv.DictReader(f))
    validate(raw)
    if args.trace:
        (args.root / "calls.csv").write_bytes(table(list(trace(args.root, raw))))
    check(args.root, raw)
    print("15 traced commands verified against the original work and executable hashes")
