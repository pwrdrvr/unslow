#!/usr/bin/env python3
"""Compare five scheduler/driver placements using the original echo body."""
import argparse
import csv
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bench import CHECKSUMS, PROFILES, host_ticks, host_delta, require

TOPOLOGIES = ("tokio", "unslow1", "tokio-ct", "unslow-ct", "unslow-separate")
CLIENTS = (1, 8, 32, 64)
_, JOBS, _, WIDTH, ROUNDS = PROFILES["echo"]


def orders(n):
    # Williams design. Every arm appears in each position equally often
    # and follows each distinct other arm equally often.
    line = [0] + [((i + 1) // 2 if i % 2 else -i // 2) % n for i in range(1, n)]
    rows = [[(arm + shift) % n for arm in line] for shift in range(n)]
    return rows + [row[::-1] for row in rows] if n % 2 else rows


def plan(study):
    if study == "placement":
        arms = [(key, "default") for key in TOPOLOGIES]
        clients = CLIENTS
    else:
        arms = [(key, n) for key in ("tokio-ct", "unslow-ct") for n in ("default", "1", "6")]
        clients = (32,)
    rand = random.Random(261227)
    rows = orders(len(arms))
    rand.shuffle(rows)
    for block, order in enumerate(rows):
        groups = [(aff, c) for aff in ("pinned", "open") for c in clients]
        rand.shuffle(groups)
        for aff, count in groups:
            for pos, idx in enumerate(order):
                yield dict(study=study, block=str(block), position=str(pos),
                           affinity=aff, clients=str(count), engine=arms[idx][0],
                           interval=arms[idx][1])


def arguments(case, binary, cpu):
    command = [str(binary), case["engine"], "echo", "1", str(JOBS),
               case["clients"], str(WIDTH), str(ROUNDS)]
    if case["interval"] != "default":
        command.append(case["interval"])
    return ["taskset", "-c", str(cpu), *command] if case["affinity"] == "pinned" else command


def validate(row, case):
    stock = case["engine"] in ("tokio", "tokio-ct")
    pool = case["engine"] in ("tokio", "unslow1")
    expected = dict(case, case="echo", budget=1, workers=int(pool), owners=1,
                    width=WIDTH, rounds=ROUNDS, jobs=JOBS, checksum=CHECKSUMS["echo"],
                    cross_edges=0, resume_changes=0)
    for k, v in expected.items():
        require(row[k] == str(v), f"wrong {k} for {case}")
    if stock:
        require(all(row[k] == "" for k in ("moves", "polls", "spawns")), "stock counters")
    else:
        require(int(row["spawns"]) == 2 * int(row["clients"]), "missing tasks")
        require(int(row["polls"]) >= int(row["spawns"]), "incomplete polling")
        require(all(int(row[k]) == 0 for k in ("moves", "batches", "handoffs")), "migration")
    wall = int(row["wall_ns"])
    user, system = int(row["user_us"]), int(row["sys_us"])
    require(wall > 0 and min(user, system) >= 0 and user + system > 0, "empty window")
    for key, value in (("cpu_ns_job", 1000 * (user + system) / JOBS),
                       ("jobs_sec", 1e9 * JOBS / wall), ("cores", 1000 * (user + system) / wall)):
        require(math.isclose(float(row[key]), value, abs_tol=0.00051), f"bad {key}")
    times = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "p999_ns", "max_ns")]
    require(sorted(times) == times and min(times) >= 0, "bad latency order")
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
            "switch count")
    if row.get("host_ticks") or row.get("steal_ticks"):
        require(0 <= int(row["steal_ticks"]) <= int(row["host_ticks"]) > 0, "steal window")


def decode(case, output):
    [result] = csv.DictReader(output.splitlines())
    row = {**case, **result}
    validate(row, case)
    return row


def collect(binary, output, study):
    allowed = sorted(os.sched_getaffinity(0))
    require(len(allowed) > 1, "need at least two CPUs for open placement")
    with output.open("x", newline="") as f:
        for i, case in enumerate(plan(study)):
            command = arguments(case, binary, allowed[0])
            start = host_ticks()
            out = subprocess.run(command, capture_output=True, check=True, text=True, timeout=20)
            delta = host_delta(start, host_ticks())
            require(not out.stderr, "use a stable, uninstrumented release binary")
            row = dict(decode(case, out.stdout), allowed=len(allowed), pin=allowed[0], **delta)
            validate(row, case)
            if not i:
                writer = csv.DictWriter(f, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def verified(path):
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    require(rows and rows[0]["study"] in ("placement", "interval"), "unknown experiment")
    require(len({(r["pin"], r["allowed"]) for r in rows}) == 1, "different hosts")
    require(int(rows[0]["allowed"]) > 1 and int(rows[0]["pin"]) >= 0, "invalid CPU mask")
    grouped = defaultdict(list)
    for row, case in zip(rows, plan(rows[0]["study"]), strict=True):
        validate(row, case)
        grouped[(row["affinity"], int(row["clients"]), row["engine"], row["interval"])].append(row)
    return grouped


def report(path):
    grouped = verified(path)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    fields = "cpu_ns_job jobs_sec p50_ns p99_ns p999_ns user_us sys_us switches polls".split()
    writer.writerow(["affinity", "clients", "engine", "interval", "samples", *fields, "steal_windows"])
    for key, members in sorted(grouped.items()):
        def median(field):
            if any(r[field] == "" for r in members):
                return ""
            return round(statistics.median(float(r[field]) for r in members), 3)
        steals = (sum(int(r["steal_ticks"]) > 0 for r in members)
                  if all(r["steal_ticks"] for r in members) else "")
        writer.writerow([*key, len(members), *map(median, fields), steals])


def paired(path):
    groups = verified(path)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("affinity clients base metric pairs median_pct min_pct max_pct lower greater".split())
    for aff in ("pinned", "open"):
        for n in CLIENTS:
            after = groups[aff, n, "unslow-ct", "default"]
            for baseline in TOPOLOGIES:
                if baseline == "unslow-ct":
                    continue
                before = groups[aff, n, baseline, "default"]
                require(len(before) == len(after) == 10, "pairing requires the placement study")
                for key in ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns"):
                    changes = [100 * (float(b[key]) / float(a[key]) - 1)
                               for a, b in zip(before, after, strict=True)]
                    stats = [round(f(changes), 3) for f in (statistics.median, min, max)]
                    writer.writerow([aff, n, baseline, key, len(changes), *stats,
                                     sum(v < 0 for v in changes), sum(v > 0 for v in changes)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--binary", type=Path, default=Path("target/release/examples/compare"))
    parser.add_argument("--study", choices=("placement", "interval"), default="placement")
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument("--report", action="store_true")
    replay.add_argument("--paired", action="store_true")
    args = parser.parse_args()
    if not args.report and not args.paired:
        collect(args.binary.resolve(), args.path, args.study)
    if args.paired:
        paired(args.path)
    else:
        report(args.path)
