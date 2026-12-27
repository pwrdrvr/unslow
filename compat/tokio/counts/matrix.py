"""Run the unedited scheduler_counts client from the pinned compatibility workspace."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import random
import resource
import subprocess

SOURCE = "33b0ed026c3b05c8cadbf94d013166b3397d193258f16b2c21e6bb943cc847da"
CONFIGS = ("stock", "before", "after")
CASES = {"forest": (12, 63), "wide": (12, 64), "one": (1, 64), "read": (0, 256)}
WIDTHS = (1, 4, 8)
ROUNDS = 12000


def plan(first, count):
    rng = random.Random(261298)
    variants = list(itertools.permutations(CONFIGS))
    jobs = list(itertools.product(CASES, WIDTHS))
    for block in range(first + count):
        matrix = list(enumerate(jobs))
        rng.shuffle(matrix)
        if block < first:
            continue
        for i, (case, n) in matrix:
            for pos, arm in enumerate(variants[(block + i) % 6]):
                yield block, case, n, pos, arm


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def host():
    with open("/proc/stat") as f:
        counters = list(map(int, f.readline().split()[1:9]))
    return counters[7], sum(counters)


def require(ok, why):
    if not ok:
        raise ValueError(why)


def check_window(w, job, rounds=ROUNDS):
    require(tuple(w[k] for k in ("block", "case", "n", "position", "arm")) == job, "order changed")
    require(w["source"] == SOURCE and w["rounds"] == rounds, "source or rounds")
    lanes, width = CASES[w["case"]]
    require(w["ops"] == lanes + rounds * width, "work mismatch")
    require(len(w["ns"]) == 3 and w["ns"] == sorted(w["ns"]) and
            all(type(v) is int and v > 0 for v in w["ns"]), "batch latencies")
    for key in ("cpu", "wall", "user_us", "system_us", "vol", "invol", "steal", "ticks"):
        require(type(w[key]) is int and w[key] >= 0, key)
    require(w["steal"] <= w["ticks"] and w["wall"] >= w["ns"][-1], "clock bounds")
    require(w["cpu"] > 0 and w["user_us"] + w["system_us"] > 0, "empty window")


def run(folder, first, count, schedule=plan, rounds=ROUNDS):
    source = folder / "tree/source/benches/examples/scheduler_counts.rs"
    require(digest(source) == SOURCE, "pinned source")
    hashes = {arm: digest(folder / arm) for arm in CONFIGS}
    require(len(set(hashes.values())) == 3, "duplicate binary")
    require(set(range(max(WIDTHS))) <= os.sched_getaffinity(0), "requires CPU IDs 0 to 7")
    for job in schedule(first, count):
        block, case, n, position, arm = job
        command = ["taskset", "-c", f"0-{n-1}", folder / arm, case, str(n), str(rounds)]
        tick = host()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        child = subprocess.run(command, check=True, timeout=90, capture_output=True, text=True)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        end = host()
        require(not child.stderr, "unexpected output")
        row = json.loads(child.stdout)
        require(row.keys() == {"cpu", "wall", "ops", "ns"}, "unexpected metrics")
        row.update(block=block, case=case, n=n, position=position, arm=arm, source=SOURCE,
                   binary=hashes[arm], rounds=rounds,
                   user_us=round(1e6 * (after.ru_utime - before.ru_utime)),
                   system_us=round(1e6 * (after.ru_stime - before.ru_stime)),
                   vol=after.ru_nvcsw - before.ru_nvcsw, invol=after.ru_nivcsw - before.ru_nivcsw,
                   steal=end[0] - tick[0], ticks=end[1] - tick[1])
        check_window(row, job, rounds)
        print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("first", type=int)
    p.add_argument("count", type=int)
    args = p.parse_args()
    run(args.folder.resolve(), args.first, args.count)
