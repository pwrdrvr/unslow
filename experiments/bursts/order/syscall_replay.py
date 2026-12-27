"""Independent Linux syscall counts from the exact binary and workload."""
import argparse
import csv
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from study import RUNS, load
from inspect_linux import ARGS, VERIFY, syscall_counts

SYSTEM_CALLS = ("futex", "sched_yield", "clock_gettime", "epoll_wait")
FIELDS = ("arm", "sha256", *VERIFY, "total", *SYSTEM_CALLS)


def controls():
    # All variants have a 512-job submission window in a prior timing series.
    examples = {}
    for name, run in RUNS.items():
        groups = load(name)
        for arm in run.arms:
            for n in (4, 8):
                key = ("skew" if name == "position" else "compare512", n, "unslow1")
                r = groups[key][arm][0]
                match = examples.setdefault((arm, n), r)
                if any(r[k] != match[k] for k in VERIFY):
                    raise ValueError("inconsistent reference")
    return examples


def trace(binary, row):
    n = int(row["budget"])
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "trace"
        cmd = ["taskset", "-c", f"0-{n-1}", "strace", "-qq", "-f", "-c", "-o", str(output),
               binary, *(row[k] for k in ARGS)]
        proc = subprocess.run(cmd, env=dict(os.environ, LC_ALL="C"), stdout=subprocess.PIPE,
                              text=True, timeout=90, check=True)
        replay, = csv.DictReader(io.StringIO(proc.stdout))
        for k in VERIFY:
            if replay[k] != row[k]:
                raise ValueError(f"trace mismatch in {k}")
        total, counts = syscall_counts(output.read_text())
        return [hashlib.sha256(binary.read_bytes()).hexdigest(), *[row[k] for k in VERIFY], total,
                *(counts.get(k, 0) for k in SYSTEM_CALLS)]


def validate(rows):
    seen = set()
    expected = controls()
    hashes = {}
    for r in rows:
        key = r["arm"], int(r["budget"])
        if key in seen or key not in expected:
            raise ValueError("extra trace")
        for k in VERIFY:
            if r[k] != expected[key][k]:
                raise ValueError(f"mismatched {k}")
        if (len(r["sha256"]) != 64 or hashes.setdefault(key[0], r["sha256"]) != r["sha256"]):
            raise ValueError("inconsistent binary")
        counts = [int(r[k]) for k in SYSTEM_CALLS]
        if min(counts) < 0 or sum(counts) > int(r["total"]):
            raise ValueError("impossible syscall counts")
        seen.add(key)
    if seen != set(expected):
        raise ValueError("missing trace")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("paths", nargs="*", help="one or more arm=path/to/compare entries")
    args = cli.parse_args()
    if args.paths:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(FIELDS)
        ref = controls()
        for pair in args.paths:
            arm, value = pair.split("=", 1)
            for n in (4, 8):
                writer.writerow([arm, *trace(Path(value), ref[arm, n])])
                sys.stdout.flush()
    else:
        with Path(__file__).with_name("syscalls.csv").open() as f:
            validate(csv.DictReader(f))
        print("Verified trace controls.")
