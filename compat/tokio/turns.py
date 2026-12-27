"""Compare the exact same current-thread program on two runtimes and a stock control."""
import argparse
from collections import Counter, defaultdict
import csv
import itertools
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile

from audit import sha
from compare import run_one
import driver
import report
from report import read, require
from stage import HERE, REV, sources

CASES = ("yield", "selfwake", "mutex", "tcp", "uds", "chain", "timer", "lanes")
ARMS = ("before", "after", "stock")
CALLS = ("epoll_wait", "epoll_pwait", "poll", "read", "write", "futex", "sched_yield")


def plan():
    orders = list(itertools.permutations(ARMS))
    rng = random.Random(270127)
    series = {c: rng.sample(orders, 6) for c in CASES}
    for rep in range(6):
        for case in rng.sample(CASES, len(CASES)):
            for pos, key in enumerate(series[case][rep]):
                yield rep, pos, case, key


def executables(source, before, after, check):
    paths = {}
    ids = {}
    for v in ARMS:
        tree = after if v == "after" else before
        manifest = json.loads((tree / "programs.json").read_text())
        driver.check_source(source, manifest)
        arm = "stock" if v == "stock" else "owner"
        file = driver.paths(manifest, "probes")[arm, "narrow"]
        paths[v] = tree / file
        ids[v] = manifest[file]
        if check:
            require(sha(paths[v]) == ids[v], f"mismatched executable {v}")
    require(len(set(ids.values())) == 3, "duplicate binaries")
    return paths, ids


def collect(path, binaries, codes):
    with path.open("x") as f:
        for rep, pos, case, v in plan():
            setting = ("stock" if v == "stock" else "owner", "narrow")
            row, = run_one("probes", {setting: binaries[v]}, {setting: codes[v]},
                           (rep, 1, case, *setting, pos), 1, False)
            row["version"] = v
            print(json.dumps(row, separators=(",", ":")), file=f, flush=True)


def summarize(rows, codes):
    import gate
    import matrix
    g = defaultdict(dict)
    for job, r in zip(plan(), rows, strict=True):
        i, pos, c, v = job
        require((r["rep"], r["position"], r["case"], r["version"]) == job, "assignment")
        require(r["binary_sha256"] == codes[v], "wrong version")
        require(r["variant"] == ("base" if v == "stock" else "candidate"), "wrong engine")
        require((r["rounds"], r["n"], r["source"]) == (matrix.ROUNDS[c], 1, REV), "workload")
        require((r["event_interval"], r["no_lifo"], r["flavor"]) == (61, False, "narrow"),
                "runtime options")
        require(r["platform"] == "linux" and 0 <= r["steal_ticks"] <= r["host_ticks"], "host")
        require(min(r[k] for k in ("user", "sys", "vol", "invol")) >= 0, "usage")
        vals = {k: s[0] for k, s in gate.metrics(r).items()}
        vals.update(switches=r["vol"] + r["invol"], sys_ms=r["sys"]*1000, user_ms=r["user"]*1000)
        g[c, v][i] = vals
    yield ["case", "metric", *ARMS, "delta", "min", "max", "wins"]
    for c in CASES:
        for metric in g[c, "before"][0]:
            vals = [[g[c, k][i][metric] for i in range(6)] for k in ARMS]
            diff = [100*(y/x-1) for x, y in zip(*vals[:2]) if x]
            changes = [round(f(diff), 3) for f in (median, min, max)] if len(diff) == 6 else [""]*3
            yield [c, metric, *[round(median(v), 3) for v in vals], *changes,
                   sum(y < x for x, y in zip(*vals[:2]))]


def parse_calls(text):
    counts = {}
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[-1] in CALLS:
            require(fields[-1] not in counts, "duplicate syscall")
            counts[fields[-1]] = int(fields[3])
    require(counts.get("epoll_wait", 0) > 0 and counts.get("write", 0) > 0, "empty trace")
    return [counts.get(k, 0) for k in CALLS]


def trace(binaries):
    import matrix
    yield ["arm", "case", "rounds", "ops", "samples", "secondary", *CALLS]
    for version in sorted(ARMS):
        for case in ("chain", "selfwake", "timer", "yield"):
            with tempfile.TemporaryDirectory() as tmp:
                log = Path(tmp) / "calls"
                args = ["strace", "-qq", "-f", "-c", "-o", log, "-e", "trace=" + ",".join(CALLS),
                        binaries[version], case, "1", "1000"]
                result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=150)
                r = json.loads(result.stdout)
                counts = tuple(r[k] for k in ("ops", "samples", "secondary"))
                require(not result.stderr and counts == matrix.expected(case, 1000), "traced work")
                yield [version, case, 1000, *counts, *parse_calls(log.read_text())]


def compare_tests(rows):
    """Require every named test, including the historical differences."""
    reference = read(HERE / "results/tests.jsonl.gz")
    wanted = {k: v for k, v in report.expected().items() if k[1] == "test"}
    old = report.tests(reference, wanted)
    stock = [v["stock"] for v in old.values()]
    new = report.tests(itertools.chain(stock, rows), wanted)
    counts = Counter()
    for key, pair in new.items():
        actual = pair["owner"]["cases"]
        require(actual == old[key]["owner"]["cases"], f"different result in {key}")
        counts.update(actual.values())
    require(len(new) == 197 and sum(counts.values()) == 1557, "different test set")
    return counts


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["collect", "report", "trace", "check-tests"])
    p.add_argument("--source", type=Path)
    p.add_argument("--before", type=Path)
    p.add_argument("--after", type=Path)
    p.add_argument("--data", type=Path)
    args = p.parse_args()
    if args.mode != "trace" and not args.data:
        p.error("supply --data")
    if args.mode == "check-tests":
        print(compare_tests(read(args.data)))
    else:
        if not (args.source and args.before and args.after):
            p.error("supply --source, --before and --after")
        if args.mode != "report":
            require(sys.platform == "linux" and not any(k.startswith("PROBE_") for k in os.environ),
                    "use Linux without probe overrides")
        source = args.source.resolve()
        list(sources(source))
        sys.path.insert(0, str(source / "benches/scheduler"))
        bins, ids = executables(source, args.before.resolve(), args.after.resolve(), args.mode != "report")
        if args.mode == "collect":
            collect(args.data, bins, ids)
        results = trace(bins) if args.mode == "trace" else summarize(read(args.data), ids)
        csv.writer(sys.stdout, lineterminator="\n").writerows(results)
