"""Check useful work and latency with the same root settings as the socket experiment."""
import argparse
from collections import defaultdict
import csv
import gzip
from hashlib import sha256
import io
from itertools import product
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

from root_wait import ARMS, env

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
if (HERE / "bench.py").exists():
    sys.path.insert(0, str(HERE))
import bench


PROFILES = dict(bench.PROFILES)
CHECKSUMS = dict(bench.CHECKSUMS)
for name, window, source in (
    ("light24", 24, "inject"), ("light33", 33, "inject"),
    ("middle24", 24, "compute"), ("middle128", 128, "compute"),
):
    _, jobs, _, _, rounds = PROFILES[source]
    PROFILES[name] = ("inject", jobs, 1, window, rounds)
    CHECKSUMS[name] = CHECKSUMS[source]


def extra_profiles():
    with (HERE / "oracle.csv").open() as fh:
        results = {(int(n), int(k)): int(c) for n, k, c in csv.reader(fh)}
    for profile in ["inject", "compute"]:
        _, jobs, _, _, rounds = PROFILES[profile]
        if results[jobs, rounds] != CHECKSUMS[profile]:
            raise ValueError("independent implementation disagrees")
    for cost, n, rounds in [("heavy", 6912, 18000), ("huge", 1536, 120000)]:
        for width in (24, 128):
            profile = cost + str(width)
            PROFILES[profile] = ("inject", n, 1, width, rounds)
            CHECKSUMS[profile] = results[n, rounds]


CONFIGS = ("reference", "stock", *ARMS)
ORDERS = tuple(tuple(CONFIGS[(shift + i) % 6] for i in (0, 1, 5, 2, 4, 3))
               for shift in range(6))


def plan(rep, costs=False):
    setups = [(c, n, 1) for c, n in product(bench.PROFILES, (1, 4, 8))]
    extras = ("light24", "light33", "middle24", "middle128")
    setups.extend((c, n, 1) for c, n in product(extras, (4, 8, 12)))
    setups.extend((c, 4, 4) for c in ("chain", "fanout", "inject", *extras))
    if costs:
        extras = ("light24", "inject", "middle24", "middle128",
                  "heavy24", "heavy128", "huge24", "huge128")
        setups = [(c, n, k) for c in extras for n, k in ((4, 1), (8, 1), (12, 1), (4, 4))]
    rng = random.Random(261528 if costs else 261428)
    jobs = [(*s, rng.randrange(6)) for s in setups]
    random.Random((261536 if costs else 261436) + rep).shuffle(jobs)
    for case, n, factor, shift in jobs:
        for pos, arm in enumerate(ORDERS[(rep + shift) % 6]):
            yield dict(profile=case, budget=n, pool=factor, block=rep, position=pos,
                       arm=arm, engine="tokio" if arm == "stock" else f"unslow{factor}")


def check(row, expected):
    for k, v in expected.items():
        if row[k] != str(v):
            raise ValueError(f"wrong {k} in {expected}")
    profile = row["profile"]
    bench.validate_row(row, profile, int(row["budget"]), row["engine"], PROFILES[profile][1],
                       profiles=PROFILES, checksums=CHECKSUMS)
    if int(row["switches"]) != int(row["voluntary"]) + int(row["involuntary"]):
        raise ValueError("switch accounting")
    if int(row["host_ticks"]) < 1:
        raise ValueError("machine counters")


def collect(root, rep, costs=False):
    name = "costs" if costs else "roots"
    commands = {k: "root_compare" if k in ARMS else "reference" for k in CONFIGS}
    run_plan(root, root / f"{name}-{rep}.csv", list(plan(rep, costs)), commands)


def run_plan(root, path, entries, commands):
    if sys.platform != "linux":
        raise ValueError("requires Linux")
    bins = {k: root / k for k in set(commands.values())}
    ids = {k: sha256(p.read_bytes()).hexdigest() for k, p in bins.items()}
    saved = []
    if path.exists():
        with path.open() as old:
            saved = list(csv.DictReader(old))
    if len(saved) > len(entries):
        raise ValueError("extra records")
    writer = None
    with path.open("a") as out:
        for i, expect in enumerate(entries):
            arm = expect["arm"]
            kind = commands[arm]
            if i < len(saved):
                check(saved[i], expect)
                if saved[i]["binary"] != ids[kind]:
                    raise ValueError("binary changed")
                continue
            name, jobs, clients, width, rounds = PROFILES[expect["profile"]]
            cmd = [bins[kind], expect["engine"], name, expect["budget"],
                   jobs, clients, width, rounds]
            before = bench.host_ticks()
            result = subprocess.run(list(map(str, cmd)), text=True, capture_output=True,
                                    check=True, timeout=40,
                                    env=env(arm) if arm in ARMS else os.environ.copy())
            system = bench.host_delta(before, bench.host_ticks())
            if result.stderr:
                raise ValueError(result.stderr)
            measured, = csv.DictReader(result.stdout.splitlines())
            row = {**expect, **measured, **system, "binary": ids[kind]}
            row = {k: str(v) for k, v in row.items()}
            check(row, expect)
            if writer is None:
                writer = csv.DictWriter(out, fieldnames=row, lineterminator="\n")
                if i == 0:
                    writer.writeheader()
            writer.writerow(row)
            out.flush()
    if any(sha256(p.read_bytes()).hexdigest() != ids[k] for k, p in bins.items()):
        raise ValueError("executable changed")
    print(path.name, "completed", len(entries), "processes")


def validate(records, costs=False):
    expected = (x for rep in range(6) for x in plan(rep, costs))
    hashes = {}
    for observed, want in zip(records, expected, strict=True):
        check(observed, want)
        arm = observed["arm"]
        code = observed["binary"]
        if len(bytes.fromhex(code)) != 32 or code != hashes.setdefault(arm in ARMS, code):
            raise ValueError("changed executable")
    if len(set(hashes.values())) != 2:
        raise ValueError("wrong executable count")


CONTRASTS = (
    ("reference", "base"), ("stock", "base"), ("stock", "both"),
    ("base", "threshold"), ("base", "spread"), ("base", "both"),
    ("threshold", "both"), ("spread", "both")
)


def summarize(rows, contrasts=CONTRASTS):
    groups = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        key = row["profile"], int(row["budget"]), int(row["pool"])
        groups[key][int(row["block"])][row["arm"]] = row
    for (profile, budget, pool), blocks in sorted(groups.items()):
        for ref, trial in contrasts:
            pairs = [(b[ref], b[trial]) for b in blocks.values()]
            row = dict(profile=profile, budget=budget, pool=pool, reference=ref, arm=trial,
                       pairs=len(pairs), checksum=pairs[0][0]["checksum"])
            for field in ("cpu_ns_job", "jobs_sec", "wall_ns", "user_us", "sys_us",
                          "switches", "p50_ns", "p99_ns", "p999_ns", "max_ns"):
                changes = [100 * (float(b[field])/float(a[field]) - 1)
                           for a, b in pairs if float(a[field])]
                row[field + "_pct"] = round(median(changes), 4) if len(changes) == len(pairs) else ""
                row[field + "_better"] = sum(float(b[field]) > float(a[field]) if field == "jobs_sec"
                                                else float(b[field]) < float(a[field]) for a, b in pairs)
            for x, j in (("ref", 0), ("arm", 1)):
                for k in ("moves", "batches", "stall_moves", "parks", "checks"):
                    values = [int(p[j][k]) for p in pairs if p[j][k]]
                    row[x+"_"+k] = median(values) if values else ""
            row["low_steal_pairs"] = sum(all(int(r["steal_ticks"])*100 <= int(r["host_ticks"])
                                             for r in pair) for pair in pairs)
            yield row


def replay(root, save, costs=False):
    name = "costs" if costs else "roots"
    output = "cost_pairs.csv" if costs else "root_pairs.csv"
    if save:
        data = []
        for i in range(6):
            with (root / f"{name}-{i}.csv").open() as f:
                data.extend(csv.DictReader(f))
    else:
        with gzip.open(root / f"{name}.csv.gz", "rt") as f:
            data = list(csv.DictReader(f))
    validate(data, costs)
    if save:
        (root / f"{name}.csv.gz").write_bytes(gzip.compress(table(data), mtime=0))
    stats = table(list(summarize(data)))
    if save:
        (root / output).write_bytes(stats)
    elif stats != (root / output).read_bytes():
        raise ValueError("different contrasts")
    print(len(data), "matched launches", sum(int(r["jobs"]) for r in data), "useful jobs",
          sum(int(r["steal_ticks"]) for r in data), "steal ticks in",
          sum(int(r["host_ticks"]) for r in data), "host ticks")


def table(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=HERE)
    parser.add_argument("--block", type=int, choices=range(6))
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--costs", action="store_true", help="independent size and cost sweep")
    opts = parser.parse_args()
    if opts.costs:
        extra_profiles()
    if opts.block is None:
        replay(opts.root, opts.write, opts.costs)
    else:
        collect(opts.root, opts.block, opts.costs)
