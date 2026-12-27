"""Controlled split. One record per lane, process usage repeated within a job."""
import csv
import random
import subprocess
import itertools
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, "scripts")
from bench import require, host_delta, host_ticks

ARMS = ("base", "rejoin", "parks")
CELLS = [("local", 1, 65536), ("split", 1, 16384), ("split", 1, 32768),
         ("split", 1, 65536), ("sync", 1, 2048), ("mixed", 1, 2048),
         ("local", 8, 200000), ("split", 8, 200000)]


def plan(arms=ARMS, cells=CELLS):
    rand = random.Random(261228)
    orders = {case: list(itertools.permutations(arms)) for case in cells}
    for v in orders.values():
        rand.shuffle(v)
    for block in range(6):
        for case in rand.sample(cells, len(cells)):
            for position, key in enumerate(orders[case][block]):
                yield block, position, key, *case


def validate(rows, job):
    block, pos, arm, mode, lanes, n = job
    require(len(rows) == lanes, "lane count")
    for lane, row in enumerate(rows):
        require((int(row["block"]), int(row["position"]), row["arm"], row["mode"],
                 int(row["lanes"]), int(row["rounds"])) == job, "different case or order")
        require(int(row["lane"]) == lane and int(row["checksum"]) == 19*n*(n-1)//2+7*n, "work")
        require(0 < int(row["completion_ns"]) <= int(row["wall_ns"]), "time")
        require(int(row["user_us"]) + int(row["sys_us"]) > 0, "empty CPU interval")
        require(0 <= int(row["steal_ticks"]) <= int(row["host_ticks"]), "steal ticks")
        require(int(row["workers"]) == (2 if lanes == 1 else 12), "wrong physical count")
        require((row["peer_start"] != row["requester_start"]) ==
                (mode != "local" and lane == lanes - 1), "initial placement")
        require(mode == "local" or int(row["setup_stall"]) >= 1, "no setup rescue")
        require(0 <= int(row["cross_replies"]) <= n, "cross-replies")
        require((row["first_local"] == "") == (int(row["cross_replies"]) == n), "colocation")
        # A remote responder can drain another message in the same poll.
        # Both participants check all n requests and replies in the executable.
        require(int(row["polls"]) >= 0, "negative polls")
        times = [int(row[k]) for k in ("p50_ns", "p99_ns", "p999_ns", "max_ns")]
        require(times == sorted(times) and times[-1] <= int(row["completion_ns"]), "times")
        for name in ("requester", "peer"):
            for at in ("_start", "_end"):
                require(0 <= int(row[name + at]) < int(row["workers"]), "worker identity")
        if row["first_local"] != "":
            require(0 <= int(row["first_local"]) <= int(row["cross_replies"]), "first local")
        require(arm != "base" or int(row["home"]) == 0, "mislabelled")
        for k in ("requester", "peer"):
            require(int(row[k+"_changes"]) > 0 or row[k+"_start"] == row[k+"_end"], "changes")
        for k in ("wall_ns", "user_us", "sys_us", "vol", "invol", "polls", "stalls",
                  "moves", "home", "parks", "steal_ticks", "host_ticks"):
            require(row[k] == rows[0][k], "process fields")


def run(binary, path, arms=ARMS, cells=CELLS):
    fingerprints = {label: sha256((binary / (label + "-peers")).read_bytes()).hexdigest()
                    for label in arms}
    require(len(set(fingerprints.values())) == len(arms), "identical variant binaries")
    with path.open("x", newline="") as f:
        for i, job in enumerate(plan(arms, cells)):
            block, pos, label, case, lanes, n = job
            args = [binary / (label + "-peers"), case, str(lanes), str(n)]
            before = host_ticks()
            output = subprocess.run(args, stdout=subprocess.PIPE, text=True, timeout=45, check=True)
            info = dict(block=block, position=pos, arm=label, **host_delta(before, host_ticks()))
            rows = [dict(info, **row) for row in csv.DictReader(output.stdout.splitlines())]
            validate(rows, job)
            if not i:
                w = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
                w.writeheader()
            w.writerows(rows)
            f.flush()


def report(path, arms=ARMS, cells=CELLS):
    from statistics import median
    from collections import defaultdict
    records = defaultdict(list)
    with path.open() as f:
        stream = csv.DictReader(f)
        for job in plan(arms, cells):
            _, _, label, case, lanes, n = job
            rows = list(itertools.islice(stream, lanes))
            validate(rows, job)
            r = rows[-1]
            completion = sorted(int(row["completion_ns"]) for row in rows)
            records[case, lanes, n, label].append([
                int(r["wall_ns"]) / 1e6,
                1e3*(int(r["user_us"])+int(r["sys_us"]))/(n*lanes),
                int(r["vol"]), int(r["invol"]), int(r["parks"]), int(r["stalls"]),
                int(r["home"]), int(r["cross_replies"]), int(r["p99_ns"])/1e3,
                completion[-1]/1e6, completion[-2]/1e6 if lanes>1 else 0,
                int(r["steal_ticks"])])
        require(next(stream, None) is None, "too many processes")
    output = csv.writer(sys.stdout, lineterminator="\n")
    output.writerow("case lanes rounds variant wall_ms cpu_ns_op vol invol parks rescues handbacks last_pair_cross last_pair_p99_us slowest_ms second_ms steal_windows".split())
    for k, rows in records.items():
        medians = [round(median(c), 3) for c in zip(*rows)]
        output.writerow([*k, *medians[:-1], sum(r[-1] > 0 for r in rows)])


if __name__ == "__main__":
    path = Path(sys.argv[1])
    if len(sys.argv) > 2:
        run(Path(sys.argv[2]), path)
    report(path)
