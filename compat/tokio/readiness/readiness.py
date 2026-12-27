"""Run one frozen Linux readiness comparison without changing any Rust source."""
from hashlib import sha256
import csv
import itertools
import json
import lzma
import os
from pathlib import Path
import sys
import time

import application

ARMS = ("base", "remote", "stock")


def plan(seeds):
    for block, (seed, order) in enumerate(zip(seeds[:6], itertools.permutations(ARMS), strict=True)):
        for pos, arm in enumerate(order):
            yield block, seed, pos, arm


def collect(tools, directory, setup=False):
    sys.path.insert(0, str(tools))
    import compare
    import stage
    source = directory / "tree-base/source"
    if len(list(stage.sources(source))) != 401:
        raise ValueError("incomplete source")
    sys.path.insert(0, str(source / "benches/scheduler"))
    import wait_pairs

    seeds = [r["seed"] for r in wait_pairs.plan() if r["arm"] == "A"]
    arms = application.ARMS if setup else ARMS
    jobs = application.plan if setup else plan
    bins = {a: directory / ("wait-" + a) for a in arms}
    hashes = {a: sha256(p.read_bytes()).hexdigest() for a, p in bins.items()}
    if len(set(hashes.values())) != len(arms):
        raise ValueError("duplicate executable")
    archive = directory / ("application" if setup else "original")
    root = archive / "times"
    archive.mkdir(exist_ok=True)
    root.mkdir(exist_ok=True)
    for i, (block, seed, pos, arm) in enumerate(jobs(seeds)):
        path = root / f"{i:02}.csv.xz"
        receipt = path.with_suffix(".json")
        if receipt.exists():
            existing = json.loads(receipt.read_text())
            assert existing["binary"] == hashes[arm] and existing["seed"] == seed
            raw = lzma.decompress(path.read_bytes())
            assert sha256(raw).hexdigest() == existing["sha256"]
        else:
            before_ns = time.time_ns()
            out, err, counters = compare.measure([bins[arm], str(seed)], os.environ.copy(), 45)
            if setup:
                counters.update(before_ns=before_ns, after_ns=time.time_ns())
            if err or out.count("\n") != 24000:
                raise ValueError((arm, err[:400], len(out)))
            raw = out.encode()
            path.write_bytes(lzma.compress(raw, preset=4))
            record = dict(**counters, source=stage.REV, binary=hashes[arm], arm=arm, pos=pos,
                          block=block, seed=seed, sha256=sha256(raw).hexdigest())
            receipt.write_text(json.dumps(record, sort_keys=True) + "\n")
        order, metrics = wait_pairs.parse(csv.reader(raw.decode().splitlines()))
        if pos == 0:
            batch = order
        assert order == batch
        times = [round(metrics["local", m, "io", "wake_to_poll_us", "p50"], 1) for m in wait_pairs.MODES]
        print(i, arm, "local p50 us", times, flush=True)
    receipts = [root / f"{i:02}.csv.json" for i, _ in enumerate(jobs(seeds))]
    (archive / "log.jsonl").write_bytes(b"".join(p.read_bytes() for p in receipts))
    for arm, path in bins.items():
        assert sha256(path.read_bytes()).hexdigest() == hashes[arm]


if __name__ == "__main__":
    if sys.platform != "linux" or not __debug__:
        raise SystemExit("Run with Python on Linux, assertions enabled")
    if len(sys.argv) != 4 or sys.argv[3] not in ("original", "application"):
        raise SystemExit("usage: readiness.py STAGING_TOOLS WORK_DIRECTORY original|application")
    collect(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3] == "application")
