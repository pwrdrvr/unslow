"""Check complete, ordered socket blocks before reporting process medians and paired effects."""
import argparse
import csv
import gzip
import itertools
import json
from pathlib import Path
import re
from statistics import median
import sys

from bounded import COUNT, REPS, SIZE
from run import HERE, MODES, ARMS, source_id, schedule, require

NUMBERS = """count held wall_ns user_us sys_us switches voluntary involuntary p50_ns p99_ns p999_ns
             max_ns yields ten_yields max_yields rep position steal ticks seq tw_before tw_after""".split()
SCHEMA = set(NUMBERS) | {"mode", "arm", "source", "binary"}
TIMES = ("p50_ns", "p99_ns", "p999_ns", "max_ns")


def read(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as f:
        return [json.loads(line) for line in f]


def identity(meta, source):
    engine = meta["engine"]
    require(meta["source"] == source and set(engine) == set(ARMS), "application or alias")
    require(len(set(engine.values())) == 2 and
            all(re.fullmatch("[0-9a-f]{64}", digest) for digest in engine.values()), "two executables")
    return engine


def validate(row, job, seq, count, engine, source, limit, per_batch):
    require(row.keys() == SCHEMA, "schema")
    require(all(type(row[k]) is int and row[k] >= 0 for k in NUMBERS), "nonnegative integers")
    require(row["seq"] == seq and seq < 64_000, "bind address")
    require(max(row["tw_before"], row["tw_after"]) < limit * 9 // 10, "socket cap")
    if seq % per_batch == 0:
        require(row["tw_before"] < limit // 10 and
                row["tw_before"] + per_batch * (count + 64) < limit * 9 // 10,
                "batch headroom")
    rep, held, mode, pos, arm = job
    require(tuple(row[k] for k in ("rep", "held", "mode", "position", "arm")) == job, "order")
    require((row["source"], row["binary"]) == (source, engine[arm]), "identity")
    require(row["switches"] == row["voluntary"] + row["involuntary"], "switch accounting")
    require(row["steal"] <= row["ticks"] and row["count"] == count, "work or guest counters")
    times = [row[k] for k in TIMES]
    require(times == sorted(times) and times[0] and times[-1] <= row["wall_ns"], "duration")
    require(row["user_us"] + row["sys_us"] > 0, "empty cpu window")
    total, over, peak = (row[k] for k in ("yields", "ten_yields", "max_yields"))
    require(mode == "yield" or not (total or over or peak), "unexpected explicit yields")
    require(0 <= over <= count and (peak >= 10) == bool(over), "cutoff")
    low = peak + max(0, over - 1) * 10
    high = peak * over + (count - over) * min(peak, 9)
    require(low <= total <= high, "yield bounds")


def verify(rows, meta, source, count=COUNT, reps=REPS, limit=65536):
    engine = identity(meta, source)
    require(count > 0 and reps > 0 and reps % 24 == 0 and len(rows) == 16 * reps, "incomplete blocks")
    checked = {}
    for seq, (row, job) in enumerate(zip(rows, schedule(reps), strict=True)):
        validate(row, job, seq, count, engine, source, limit, 16 * SIZE)
        rep, held, mode, pos, arm = job
        checked[held, mode, arm, rep] = row
    return checked


def metrics(r):
    n = r["count"]
    return dict(cpu_us=(r["user_us"] + r["sys_us"]) / n, wall_us=r["wall_ns"] / n / 1000,
                user_us=r["user_us"] / n, sys_us=r["sys_us"] / n, switches=r["switches"] / n,
                **{k.replace("_ns", "_us"): r[k] / 1000 for k in TIMES})


def pairs(data, reps, held, before, after):
    def measure(key):
        mode, arm = key
        return [metrics(data[held, mode, arm, r]) for r in range(reps)]

    a, b = measure(before), measure(after)
    for key in a[0]:
        vals = [(x[key], y[key]) for x, y in zip(a, b, strict=True)]
        rel = [100 * (v / u - 1) for u, v in vals if u]
        yield dict(held=held, baseline="-".join(before), variant="-".join(after), metric=key,
                   before=median(u for u, v in vals), after=median(v for u, v in vals),
                   fewer=sum(v < u for u, v in vals), pairs=len(vals),
                   shift_pct=median(rel) if len(rel) == len(vals) else "",
                   min_pct=min(rel) if len(rel) == len(vals) else "",
                   max_pct=max(rel) if len(rel) == len(vals) else "")


def effects(data, reps):
    for held in (0, 3):
        for mode in MODES:
            yield from pairs(data, reps, held, (mode, ARMS[0]), (mode, ARMS[1]))
        for arm, mode in itertools.product(ARMS, MODES[1:]):
            yield from pairs(data, reps, held, ("yield", arm), (mode, arm))


def report(data, reps):
    rows = list(effects(data, reps))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    for line in rows:
        writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in line.items()})
    for held, arm in itertools.product((0, 3), ARMS):
        part = [data[held, "yield", arm, r] for r in range(reps)]
        many = sum(x["ten_yields"] for x in part)
        n = sum(x["count"] for x in part)
        print(arm, held, many, "of", n, "at or above ten yields,", max(x["max_yields"] for x in part),
              "maximum", file=sys.stderr)
    rows = list(data.values())
    print(len(rows), "launches,", sum(x["count"] for x in rows), "checked pairs,",
          sum(bool(x["steal"]) for x in rows), "with steal,",
          sum(x["steal"] for x in rows), "ticks of", sum(x["ticks"] for x in rows),
          file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=HERE)
    p.add_argument("--runtime", type=Path, default=HERE.parents[2])
    p.add_argument("--count", type=int, default=COUNT)
    p.add_argument("--reps", type=int, default=REPS)
    args = p.parse_args()
    path = args.data / "windows.jsonl.gz"
    if not path.exists():
        path = path.with_suffix("")
    source = source_id(HERE / "accept.rs", args.runtime / "examples/shared/usage.rs")
    meta = json.loads((args.data / "build.json").read_text())
    limit = int((args.data / "tw_limit").read_text())
    report(verify(read(path), meta, source, args.count, args.reps, limit), args.reps)


if __name__ == "__main__":
    main()
