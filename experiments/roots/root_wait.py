"""One executable, four runtime configurations and one unchanged async body."""
import argparse
import csv
from hashlib import sha256
import json
import lzma
import os
from pathlib import Path
import sys
import time


HERE = Path(__file__).resolve().parent
ARMS = {"base": (32, True), "threshold": (16, True), "spread": (32, False), "both": (16, False)}
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


def plan(seeds):
    for i, seed in enumerate(seeds):
        order = ORDERS[i % 4]
        if i >= 4:
            order = order[::-1]
        for pos, k in enumerate(order):
            arm = list(ARMS)[k]
            depth, batch = ARMS[arm]
            yield dict(block=i, seed=seed, pos=pos, arm=arm, depth=depth, batch=batch)


def env(arm):
    depth, batch = ARMS[arm]
    return dict(os.environ, UNSLOW_DEPTH=str(depth), UNSLOW_BATCH=str(batch).lower())


def gather(root, binary, src):
    import compare
    import stage
    from report import SEEDS, check

    check(len(list(stage.sources(src))) == 401, "workload inventory")
    sys.path.append(str(src / "benches/scheduler"))
    executable = sha256(binary.read_bytes()).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    times = root / "times"
    times.mkdir(exist_ok=True)
    entries = []
    for idx, row in enumerate(plan(SEEDS)):
        path = times / f"{idx:02}.csv.xz"
        receipt = path.with_suffix(".json")
        item = dict(**row, binary=executable, source=stage.REV)
        if receipt.exists():
            record = json.loads(receipt.read_text())
            check(all(record[k] == v for k, v in item.items()), "resume mismatch")
        else:
            before = time.time_ns()
            out, err, clock = compare.measure([binary, str(row["seed"])], env(row["arm"]), 45)
            after = time.time_ns()
            check(not err and out.count("\n") == 24000, "work failed " + err[:300])
            trace = out.encode("ascii")
            path.write_bytes(lzma.compress(trace, preset=4))
            record = dict(**item, before_ns=before, after_ns=after, **clock,
                          sha256=sha256(trace).hexdigest())
            receipt.write_text(json.dumps(record, sort_keys=True) + "\n")
        entries.append(receipt.read_bytes())
        print(idx, row["arm"], record["wall"], flush=True)
    check(sha256(binary.read_bytes()).hexdigest() == executable, "executable changed")
    (root / "log.jsonl").write_bytes(b"".join(entries))


def replay(root, write, src):
    from report import (SOURCE, SEEDS, check, observations, paired, parse,
                        summary, table)
    from periods import counts
    if src:
        sys.path.insert(0, str(src / "benches/scheduler"))
        import wait_pairs
        check(tuple(r["seed"] for r in wait_pairs.plan() if r["arm"] == "A")[:8] == SEEDS,
              "unexpected upstream seeds")
    binary = None
    last = 0
    stats = []
    peaks = []
    original = None
    receipts = list(map(json.loads, (root / "log.jsonl").read_text().splitlines()))
    for idx, (r, expected) in enumerate(zip(receipts, plan(SEEDS), strict=True)):
        check(all(r[k] == v for k, v in expected.items()), "plan or runtime argument")
        binary = binary or r["binary"]
        check(binary == r["binary"] and len(bytes.fromhex(binary)) == 32, "binary")
        check(r["source"] == SOURCE and r["platform"] == "linux", "source")
        check(last < r["before_ns"] < r["after_ns"], "chronology")
        last = r["after_ns"]
        check(r["wall"] >= 959 * 0.0104 and r["user"] > 0 and
              min(r["sys"], r["vol"], r["invol"]) >= 0, "counters")
        check(0 <= r["steal_ticks"] <= r["host_ticks"] and r["host_ticks"] > 0, "machine")
        raw = lzma.decompress((root / "times" / f"{idx:02}.csv.xz").read_bytes())
        check(sha256(raw).hexdigest() == r["sha256"], "timestamps")
        order, waves = parse(raw)
        if r["pos"] == 0:
            original = order
        check(original == order, "arrival order")
        cells = list(observations(r, waves))
        if src:
            _, oracle = wait_pairs.parse(csv.reader(raw.decode().splitlines()))
            for cell in cells:
                if cell["shape"] == "all":
                    continue
                key = ("local" if cell["origin"] == "worker" else "remote", cell["shape"])
                for metric, family, k in [("wake_poll", "io", "wake_to_poll_us"),
                                          ("jobs", "wave", "duration_us")]:
                    for q in ("p50", "p95", "p99", "max"):
                        check(cell[f"{metric}_{q}_ns"]/1000 == oracle[key + (family, k, q)],
                              "upstream check")
        peaks.append(dict(**expected, **counts(waves), user=r["user"], sys=r["sys"],
                          vol=r["vol"], invol=r["invol"], steal=r["steal_ticks"], ticks=r["host_ticks"]))
        stats.extend(cells)

    comparisons = []
    for reference, other in (("base", "threshold"), ("base", "spread"), ("base", "both"),
                             ("threshold", "both"), ("spread", "both")):
        selection = [dict(row, arm="base" if row["arm"] == reference else other)
                     for row in stats if row["arm"] in (reference, other)]
        comparisons.extend(dict(reference=reference, **p) for p in paired(selection))
    for name, data in (("summary", summary(stats)), ("pairs", comparisons),
                       ("processes", stats), ("peaks", peaks)):
        path = root / (name + ".csv")
        content = table(data)
        if write:
            path.write_bytes(content)
        else:
            check(path.read_bytes() == content, name)
    print(len(receipts), "processes", len(peaks)*960, "reads", len(peaks)*23040, "calculations")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--write", action="store_true")
    p.add_argument("--upstream", type=Path)
    p.add_argument("--lab", type=Path, default=HERE.parents[1] / "compat/tokio")
    args = p.parse_args()
    sys.path.append(str(args.lab.resolve()))
    sys.path.insert(0, str(args.lab.resolve() / "readiness"))
    if args.binary:
        if not args.upstream or sys.platform != "linux":
            p.error("gather on Linux with verified source inputs")
        gather(args.root, args.binary.resolve(), args.upstream)
    replay(args.root, args.write, args.upstream)
