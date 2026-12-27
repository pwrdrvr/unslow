"""Validate fresh and saved rows. Compare only launches in the same block."""

from collections import defaultdict
import csv
import gzip
from io import StringIO
from pathlib import Path
from statistics import median

import plans
from plans import bench
import cases

HERE = Path(__file__).resolve().parent
FIXED = {
    (4096, 24): 17515981296588375408,
    (32768, 24): 12995073533474396254,
    (100000, 24): 4864183162546895100,
    (100000, 0): 5000050000,
}
TICKETS = (("old", "sole"), ("repeat", "sole"), ("old", "repeat"))
ALL_TICKETS = (*TICKETS, ("old", "single"), ("repeat", "single"), ("sole", "single"))
WAKE = (("base", "armed"), ("base", "flag"), ("base", "both"), ("armed", "both"), ("flag", "both"))
PAIRS = {
    "requests": (*TICKETS, ("stock", "old"), ("stock", "sole")),
    "paired-requests": ALL_TICKETS,
    "post": ALL_TICKETS,
    "balanced": ALL_TICKETS,
    "modes": (
        ("stock", "stock-ct"),
        ("stock", "owner"),
        ("owner", "owner-ct"),
        ("owner", "reserve"),
        ("owner", "separate"),
        ("stock-ct", "owner-ct"),
        ("stock-ct", "separate"),
        ("owner-ct", "separate"),
    ),
    "turn": WAKE,
    "wait": WAKE,
}
MANIFESTS = ("submissions", "executables", "wait", "pool")


def label(name, row):
    if name in plans.MULTI:
        return row["engine"]
    return row["variant"] if "variant" in row else row["arm"]


def validate(name, spec, row):
    bench.require(spec.items() <= row.items(), "settings or order")
    jobs = int(row["jobs"])
    elapsed, user, system = (int(row[k]) for k in ("wall_ns", "user_us", "sys_us"))
    bench.require(elapsed > 0 and min(user, system) >= 0 and user + system > 0, "usage")
    bench.require(0 <= int(row["steal_ticks"]) <= int(row["host_ticks"]), "host time")
    bench.require(min(int(row[k]) for k in ("voluntary", "involuntary")) >= 0, "switches")
    if name == "pool":
        profile = row["profile"]
        bench.validate_row(
            row, profile, int(spec["allowed"]), spec["engine"], bench.PROFILES[profile][1]
        )
        bench.require(
            int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]), "switches"
        )
        if row["engine"] == "tokio":
            bench.require(row["moves"] == row["parks"] == "", "stock counters")
        return
    if name in ("post", "balanced", "wait"):
        waves = 1 if name == "wait" else 16
        bench.require(
            jobs == 8192 * waves and int(row["checksum"]) == jobs * 8191 // 2, "gated work"
        )
        if name == "wait":
            bench.require(row["waiting"] == row["waiters"], "waiting count")
        return
    sums = FIXED.copy()
    if name == "long":
        n, c, digest = map(int, (HERE / "oracle.csv").read_text().strip().split(","))
        bench.require((n, c) == (1048576, 24), "long oracle")
        sums[n, c] = digest
    bench.require((jobs, int(spec["rounds"])) in sums, "unknown checksum")
    cases.validate(row, spec, sums)
    if spec["workers"] == "1" and spec.get("arm") != "reserve":
        bench.require(all(int(row[k]) == 0 for k in ("checks", "handoffs", "moves")), "transfer")


def binaries(folder):
    output = {}
    for name in MANIFESTS:
        for line in (folder / (name + ".sha256")).read_text().splitlines():
            digest, program = line.split()
            bench.require(program not in output and len(bytes.fromhex(digest)) == 32, "binary hash")
            output[program] = digest
    bench.require(len(output) == 19 and len(set(output.values())) == 18, "independent builds")
    bench.require(output["pool-base"] == output["old-compare"], "baseline compare")
    output["modes"] = output["base"]
    return output


def load(folder, name, hashes):
    if name == "post":
        source = (folder / "post.csv").open()
    else:
        source = gzip.open(folder / (name + ".csv.gz"), "rt")
    with source:
        rows = list(csv.DictReader(source))
    for row, spec in zip(rows, plans.plan(name), strict=True):
        validate(name, spec, row)
        cmd = plans.command(name, spec, folder)
        bench.require(hashes[cmd[3].name] == row["binary"], "unexpected binary")
    return rows


def table(records):
    rows = list(records)
    buf = StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode()


def metrics(row):
    fields = (
        "wall_ns",
        "user_us",
        "sys_us",
        "voluntary",
        "involuntary",
        "p50_ns",
        "p99_ns",
        "p999_ns",
        "max_ns",
        "moves",
        "parks",
        "checks",
        "handoffs",
    )
    stats = {k: int(row[k]) for k in fields if row.get(k)}
    n = int(row["jobs"])
    stats.update(
        cpu_ns_job=1000 * (stats["user_us"] + stats["sys_us"]) / n,
        wall_ns_job=stats["wall_ns"] / n,
        jobs_sec=1e9 * n / stats["wall_ns"],
    )
    return stats


def report(name, rows):
    keys = plans.LABELS[name]
    groups = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        setting = tuple(row[k] for k in keys)
        groups[setting][row["block"]][label(name, row)] = metrics(row)
    for setting, blocks in sorted(groups.items()):
        for left, right in PAIRS.get(name, (("base", "both"),)):
            for field in blocks["0"][left]:
                x = [b[left][field] for b in blocks.values()]
                y = [b[right][field] for b in blocks.values()]
                ratio = [100 * (b / a - 1) for a, b in zip(x, y) if a]
                yield dict(
                    zip(keys, setting),
                    before=left,
                    after=right,
                    metric=field,
                    first=median(x),
                    second=median(y),
                    pairs=len(blocks),
                    better=sum(b > a if field == "jobs_sec" else b < a for a, b in zip(x, y)),
                    pct=round(median(ratio), 4) if len(ratio) == len(blocks) else "",
                )
