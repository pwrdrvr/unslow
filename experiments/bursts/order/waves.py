"""Validate the per-worker spans and wake counts. Never mix these clocks into study.py."""
import argparse
import csv
import gzip
from itertools import groupby
import json
import os
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

from study import HERE, bench

PROFILE = "skew"
CASE, JOBS, CLIENTS, WIDTH, ROUNDS = bench.PROFILES[PROFILE]
ARMS = {"stock": ("unslow1", "tokio"), "wakes": ("base", "bounded")}


def plan(name):
    for block in range(6):
        for n in ((8, 4) if block % 2 else (4, 8)):
            for label in ARMS[name][::-1 if block % 2 else 1]:
                yield block, n, label


def wave(rows, events):
    bench.require(len(rows) == WIDTH, "missing child")
    w = rows[0]["wave"]
    end = rows[-1]["observed_ns"]
    start = rows[0]["issued_ns"]
    last = rows[-1]["issued_ns"]
    prev, obs, previous_end = start, last, start
    by = {}
    for i, r in enumerate(rows):
        bench.require((r["wave"], r["client"], r["slot"]) == (w, 0, i), "child identity")
        bench.require(r["from"] == rows[0]["from"], "producer changed during submission")
        bench.require(prev <= r["issued_ns"] <= r["entered_ns"] <= r["finished_ns"]
                      <= r["observed_ns"] <= end and obs <= r["observed_ns"], "clock order")
        bench.require(r["earlier_ns"] == max(0, previous_end - r["finished_ns"]), "earlier sibling")
        prev, obs = r["issued_ns"], r["observed_ns"]
        previous_end = max(previous_end, r["finished_ns"])
        by.setdefault(r["on"], []).append(r)
    workers = []
    for worker, jobs in sorted(by.items()):
        workers.append([worker, len(jobs), min(j["entered_ns"] for j in jobs) - start,
                        max(j["finished_ns"] for j in jobs) - start,
                        min(j["slot"] for j in jobs), max(j["slot"] for j in jobs),
                        sum(j["finished_ns"] - j["entered_ns"] for j in jobs)])
    offers = []
    while events and events[-1][0] <= end:
        t, *fields = events.pop()
        bench.require(t >= start, "transfer between waves")
        offers.append([t - start, *fields])
    return dict(wave=w, producer=rows[0]["from"], last_joiner=rows[-1]["resumed"],
                issue=last-start, finish=previous_end-start, seen=end-start,
                started=sum(r["entered_ns"] < last for r in rows),
                done=sum(r["finished_ns"] < last for r in rows),
                workers=workers, offers=offers)


def collect(name, root):
    with (root / "waves.jsonl").open("x") as stream, TemporaryDirectory(dir=root) as tmp:
        trace = Path(tmp) / "events.csv"
        for block, n, label in plan(name):
            engine = "tokio" if label == "tokio" else "unslow1"
            binary = root / ("unslow1" if name == "stock" else label) / "target/release/examples/order"
            cmd = ["taskset", "-c", f"0-{n-1}", str(binary), engine, CASE, str(n),
                   str(JOBS), str(CLIENTS), str(WIDTH), str(ROUNDS)]
            env = dict(os.environ, FANOUT_TRACE=str(trace), FANOUT_ALL="1")
            start = bench.host_ticks()
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45, check=True)
            delta = bench.host_delta(start, bench.host_ticks())
            lines = p.stdout.splitlines()
            r, = csv.DictReader(lines[2:])
            r.update(delta)
            bench.validate_row(r, PROFILE, n, engine, JOBS)
            clock, = csv.DictReader(lines[:2])
            events, extra = [], {}
            releases = p.stderr.splitlines()
            if name == "wakes":
                counter, *releases = releases
                bench.require(counter.startswith("wakes,"), "missing counts")
                local, remote = map(int, counter.split(",")[1:])
                extra = dict(label=label, local=local, remote=remote)
            for line in releases:
                *fields, kind = line.split(",")
                events.append([*map(int, fields), kind])
            events.sort(reverse=True)
            with trace.open() as f:
                rows = ({k: int(v) for k, v in line.items()} for line in csv.DictReader(f))
                ordered = sorted(rows, key=lambda x: (x["wave"], x["slot"]))
                waves = [wave(list(chunk), events) for _, chunk in groupby(ordered, key=lambda x: x["wave"])]
            bench.require(not events, "extra transfers")
            trace.unlink()
            record = dict(**extra, block=block, engine=engine, budget=n, row=r, clock=clock, waves=waves)
            print(json.dumps(record, separators=(",", ":")), file=stream, flush=True)


def check(records, name):
    for (block, n, label), line in zip(plan(name), records, strict=True):
        engine = "tokio" if label == "tokio" else "unslow1"
        bench.require((line["block"], line["budget"], line.get("label", line["engine"]), line["engine"])
                      == (block, n, label, engine), "diagnostic order")
        row = line["row"]
        bench.validate_row(row, PROFILE, n, engine, JOBS)
        if name == "wakes":
            bench.require(min(line["local"], line["remote"]) >= 0 and
                          line["local"] + line["remote"] <= JOBS, "wake total")
        bench.require(len(line["waves"]) == JOBS // WIDTH, "wave count")
        edges = 0
        for index, w in enumerate(line["waves"]):
            bench.require(index == w["wave"] and 0 <= w["done"] <= w["started"] <= WIDTH,
                          "wave sequence or amount of overlap")
            bench.require(0 <= w["issue"] <= w["finish"] <= w["seen"] <= int(row["wall_ns"]),
                          "wave times")
            spans = w["workers"]
            bench.require(len({x[0] for x in spans}) == len(spans)
                          and sum(x[1] for x in spans) == WIDTH, "worker counts")
            bench.require(w["finish"] == max(x[3] for x in spans), "last finish")
            for worker, count, first, last, lo, hi, body in spans:
                bench.require(0 <= lo <= hi < WIDTH and 0 < count <= hi-lo+1, "slot range")
                bench.require(0 <= first <= last and 0 <= body <= last-first, "worker span")
                if worker != w["producer"]:
                    edges += count
            prev = 0
            for t, owner, dest, count, depth, reason in w["offers"]:
                bench.require(prev <= t <= w["seen"] and 0 < count <= min(depth, 256), "transfer")
                bench.require(-1 <= owner < n and 0 <= dest < n and owner != dest, "owner")
                bench.require(reason in ("Stall", "Delay", "Overload"), "transfer reason")
                prev = t
            if engine == "tokio":
                bench.require(not w["offers"], "unslow offers on stock")
        bench.require(edges == int(row["cross_edges"]) <= int(line["clock"]["crossed"]), "edges")


def report(name, records):
    check(records, name)
    for n in (4, 8):
        for label in ARMS[name]:
            part = [r for r in records if r["budget"] == n and r.get("label", r["engine"]) == label]
            waves = [w for r in part for w in r["waves"]]
            last = sum(any(x[0] == w["producer"] and x[3] == w["finish"] for x in w["workers"])
                       for w in waves)
            counts = [median(r[k] for r in part) for k in ("local", "remote")] if name == "wakes" else []
            print(name, n, label, len(waves), "producer last", last, "median issue/finish/seen us",
                  *[round(median(w[k] for w in waves) / 1000, 2) for k in ("issue", "finish", "seen")],
                  *counts)
            equal = [w for w in waves if len(w["workers"]) == n and len(w["offers"]) == n-1
                     and len({x[2] for x in w["offers"]}) == n-1
                     and all(x[1] == w["producer"] and x[-1] == "Overload" for x in w["offers"])
                     and all(x[1] == WIDTH // n for x in w["workers"])]
            if equal:
                print("equal shares", len(equal), "producer/helper median spans us",
                      *[round(median((x[3]-x[2])/1000 for w in equal for x in w["workers"]
                                     if (x[0] == w["producer"]) == own), 2) for own in (True, False)])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run", choices=ARMS)
    cli.add_argument("--root", type=Path)
    opts = cli.parse_args()
    if opts.run:
        if not opts.root:
            cli.error("provide a fresh --root with built diagnostic executables")
        collect(opts.run, opts.root)
        report(opts.run, list(map(json.loads, (opts.root / "waves.jsonl").read_text().splitlines())))
    else:
        for name in ARMS:
            with gzip.open(HERE / "data" / f"{name}.jsonl.gz") as f:
                report(name, list(map(json.loads, f)))
