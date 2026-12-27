"""Replay full-size unchanged applications against four builds per series."""
import argparse
from pathlib import Path
import hashlib
import json
import sys
import random
import itertools

HERE = Path(__file__).resolve().parent
CROSSED = ("base", "move", "driver", "both")
FOLLOW = ("base", "move", "restart", "adapt")
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
CASES = {
    "actors": ("chain", "ping", "lanes"),
    "others": ("yield", "selfwake", "mutex", "watchdog", "tree", "overflow", "cancel",
               "tiny", "refresh", "renew"),
    "delivery": ("local", "frames", "mixed", "remote"),
    "tension": ("renew", "refresh", "watchdog", "overflow", "mutex", "yield"),
    "socket": ("tcp", "uds"),
    "main": ("chain", "ping", "yield", "frames", "watchdog", "renew"),
    "busy": ("local", "mixed", "mutex", "tiny", "refresh", "overflow", "selfwake"),
}


def labels(group):
    return FOLLOW if group in ("main", "busy") else CROSSED


def size(group):
    if group == "tension":
        return 24, (4, 8)
    if group == "socket":
        return 4, (1, 4)
    return 8, (1, 4, 8)


def plan(group, first, count, cpus):
    names = labels(group)
    seed = 261301 if names == FOLLOW else (261291 if group == "tension" else 261287)
    rng = random.Random(seed)
    for rep in range(first + count):
        settings = list(itertools.product(enumerate(CASES[group]), enumerate(cpus)))
        rng.shuffle(settings)
        if rep < first:
            continue
        for (i, case), (j, n) in settings:
            for pos, idx in enumerate(ORDERS[(rep + i + j) % 4]):
                yield rep, case, n, pos, names[idx]


def main(work, group):
    if sys.platform != "linux":
        raise SystemExit("Collect on Linux. Saved runs can be replayed offline on any platform.")
    sys.path.insert(0, str(HERE.parent))
    import stage
    import compare

    source = work / "tree-base" / "source"
    if len(list(stage.sources(source))) != 401:
        raise ValueError("source inventory")
    sys.path.insert(0, str(source / "benches/scheduler"))
    bins = {(a, "probe"): work / (a + "-probe") for a in labels(group)}
    codes = {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in bins.items()}
    if len(set(codes.values())) != 4:
        raise ValueError("duplicate binary")
    for rep, case, n, pos, arm in plan(group, 0, *size(group)):
        job = (rep, n, case, arm, "probe", pos)
        row, = compare.run_one("probes", bins, codes, job, 1, False)
        row["variant"] = arm
        print(json.dumps(row, sort_keys=True), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("build", type=Path)
    p.add_argument("group", choices=CASES)
    args = p.parse_args()
    main(args.build.resolve(), args.group)
