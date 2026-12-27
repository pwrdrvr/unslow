"""Check scheduled launches, input counts, published answers and coordinator coverage."""
from collections import defaultdict
import argparse
import csv
import gzip
import math
from pathlib import Path
import re
from statistics import median
import sys
from matched import ARMS, FIELDS, INTS, COUNTERS, check, plan


def read(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as stream:
        yield from csv.DictReader(stream)


def values(data, job, digests, answers):
    block, position, arm, shape, n, m, gap = job
    row = dict(data)
    check(set(row) == set(FIELDS), "csv fields")
    for key, value in list(row.items()):
        if key not in ("binary", "shape", "arm", "samples", "mach", "unix"):
            if key in COUNTERS and arm not in ARMS:
                check(value == "", "unexpected instrumentation")
                row.pop(key)
            else:
                row[key] = int(value)
                check(row[key] >= 0, key)
    check(tuple(row[k] for k in ("block","position","arm","shape","n","mult","gap_us")) == job,
          "invocation order")
    digest = row["binary"]
    executable = "probe" if arm in ARMS else arm
    check(re.fullmatch("[0-9a-f]{64}", digest) and digests.setdefault(executable,digest)==digest, "binary")
    check(row["steal"] <= row["ticks"] and row["wall_ns"] and row["mach"]==row["unix"]=="",
          "host accounting")
    check(row["switches"] == row["voluntary"] + row["involuntary"], "switch count")
    row["cpu_us"] = row["user_us"] + row["sys_us"]
    jobs = dict(compute=n,waves=32*n,light=4096,slots=192,late=24,idle=0,hold=0)[shape]
    check(row["jobs"] == jobs and answers.setdefault((shape,n),row["checksum"])==row["checksum"],
          "useful work")
    check(row["spawns"]==jobs*(2 if shape=="late" else 1), "accepted jobs")
    check(row["spawns"] <= row["polls"] <= jobs*(3 if shape=="late" else 1), "polls")
    check(row["stalls"] <= row["moves"] <= row["spawns"], "moves")
    if shape == "late":
        check(row["stalls"] == row["moves"] == jobs, "missing rescue")
    if n*m == 1:
        check(row["moves"] == row["checks"] == 0, "single worker")
    if arm in ARMS:
        check(row["threshold"] == int(INTS[arm]), "mode")
        if arm == "off" or n*m == 1:
            check(all(row[k]==0 for k in COUNTERS[1:]), "inactive")
        check(row["armed_at_start"] + row["armed"] >=
              row["recalls_at_start"] + row["recalls"], "recall count")
    samples = sorted(map(int,row["samples"].split()))
    expected = dict(compute=1,waves=32,light=4096//n,slots=192,late=24,idle=0,hold=0)[shape]
    check(len(samples)==expected, "sample count")
    if samples:
        check(0 <= samples[0] <= samples[-1] <= row["wall_ns"], "durations")
        for p in (50,99,100):
            row[f"p{p}_us"] = samples[math.ceil(expected*p/100)-1] / 1000
    return row


def verify(mode, raw, reps=6, digests=None, answers=None):
    check(reps > 0 and reps % 6 == 0, "complete rotations")
    digests = {} if digests is None else digests
    answers = {} if answers is None else answers
    trials = defaultdict(lambda: defaultdict(dict))
    for r, key in zip(raw, plan(mode,0,reps), strict=True):
        row = values(r,key,digests,answers)
        b, _, arm, *case = key
        trials[tuple(case)][b][arm] = row
    check(len(set(digests.values()))==len(digests), "same binary for nominally different builds")
    return trials


def contrast(trials):
    for case, blocks in sorted(trials.items()):
        shape,n,m,gap = case
        control, *others = ARMS if "off" in blocks[0] else ("normal","wait")
        fields = ["cpu_us","wall_ns","sys_us","user_us","switches","checks","moves",
                  "voluntary","involuntary","handoffs"]
        if "armed" in blocks[0][control]:
            fields.extend(("armed_at_start","armed","recalls"))
        if "p50_us" in blocks[0][control]:
            fields.extend(("p50_us","p99_us","p100_us"))
        for arm in others:
            for metric in fields:
                pairs=[(t[control][metric],t[arm][metric]) for t in blocks.values()]
                rates=[100*(y/x-1) for x,y in pairs if x]
                deltas=[y-x for x,y in pairs]
                yield dict(shape=shape,owners=n,mult=m,gap_us=gap,arm=arm,metric=metric,
                           before=median(x for x,y in pairs),after=median(y for x,y in pairs),
                           change=median(deltas),lower=sum(x<0 for x in deltas),
                           higher=sum(x>0 for x in deltas),pairs=len(pairs),
                           median_pct=median(rates) if len(rates)==len(pairs) else "",
                           min_pct=min(rates) if rates else "",max_pct=max(rates) if rates else "")


def report(trials):
    writer=None
    for row in contrast(trials):
        if writer is None:
            writer=csv.DictWriter(sys.stdout,list(row),lineterminator="\n")
            writer.writeheader()
        writer.writerow({k: round(v,4) if isinstance(v,float) else v for k,v in row.items()})
    all_rows=[r for blocks in trials.values() for t in blocks.values() for r in t.values()]
    print(len(all_rows),"launches",sum(r["steal"] for r in all_rows),"steal /",
          sum(r["ticks"] for r in all_rows),"ticks",file=sys.stderr)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["switch","boundary","build","charge"])
    p.add_argument("file",type=Path)
    p.add_argument("--reps",type=int,default=6)
    args=p.parse_args()
    report(verify(args.mode,read(args.file),args.reps))
