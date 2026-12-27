"""Matched, full-sized scheduler controls for the notification policy."""
import hashlib
import json
import os
from pathlib import Path
import random
import sys


def plan(matrix, rep):
    rng = random.Random(261421 + rep // 2)
    jobs = [(c, n, rng.randrange(2)) for c in matrix.ROUNDS for n in (1, 4, 8)]
    rng.shuffle(jobs)
    if rep % 2:
        jobs.reverse()
    for case, n, swap in jobs:
        for position in range(2):
            arm = ("base", "remote")[position ^ swap ^ (rep % 2)]
            yield (rep, n, case, arm, "probe", position)


def collect(tools, work, rep):
    if sys.platform != "linux" or any(k in os.environ for k in ("PROBE_NO_LIFO", "PROBE_EVENT_INTERVAL")):
        raise ValueError("use Linux, unmodified scheduling defaults")
    sys.path.insert(0, str(tools))
    import stage
    import compare
    source = work / "tree-base/source"
    if len(list(stage.sources(source))) != 401:
        raise ValueError("source")
    sys.path.insert(0, str(source / "benches/scheduler"))
    import matrix

    bins = {(a, "probe"): work / ("probe-" + a) for a in ("base", "remote")}
    hashes = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k,p in bins.items()}
    if len(set(hashes.values())) != len(hashes):
        raise ValueError("same binaries")
    path = work / f"pair-{rep}.jsonl"
    previous = list(map(json.loads,path.read_text().splitlines())) if path.exists() else []
    with path.open("a") as out:
        for index, job in enumerate(plan(matrix, rep)):
            if index < len(previous):
                r = previous[index]
                observed = tuple(r[k] for k in ("rep","n","case","arm","flavor","position"))
                if job != observed or hashes[job[3],"probe"] != r["binary_sha256"]:
                    raise ValueError("resume mismatch")
                continue
            row, = compare.run_one("probes",bins,hashes,job,1,False)
            row["arm"] = job[3]
            row["variant"] = "base" if job[3]=="base" else "candidate"
            print(json.dumps(row, sort_keys=True), file=out, flush=True)
    if len(path.read_text().splitlines()) != 192:
        raise ValueError("number of cases")
    print(rep, hashlib.sha256(path.read_bytes()).hexdigest(), "192 launches", flush=True)


if __name__ == "__main__":
    collect(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]))
