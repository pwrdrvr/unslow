"""Ten times as many waves. Same already-built executables, no optional reruns."""
import argparse
import csv
from pathlib import Path
import sys
import matrix
import report

ROUNDS = 120000


def plan(first, count):
    for block in range(first, first+count):
        for n in ((4,8) if block % 4 in (0,3) else (8,4)):
            pair = ("before","after") if (block + n//4) % 2 else ("after","before")
            for pos, arm in enumerate(pair):
                yield block, "wide", n, pos, arm


def changes(groups):
    for (case, n), trials in sorted(groups.items()):
        for key in ("cpu_ns","wall_ns","p50_ns","p99_ns","p999_ns","child_user_ns","child_system_ns","voluntary","involuntary"):
            pairs=[(report.metrics(t["before"])[key],report.metrics(t["after"])[key]) for t in trials.values()]
            ratios=[100*(b/a-1) for a,b in pairs if a]
            yield dict(workers=n,metric=key,before=report.median(a for a,_ in pairs),after=report.median(b for _,b in pairs),
                       change_pct=report.median(ratios) if len(ratios)==len(pairs) else "",
                       lower=sum(a>b for a,b in pairs),higher=sum(a<b for a,b in pairs))


def render(rows):
    selected={}
    bins={}
    for r, job in zip(rows,plan(0,20),strict=True):
        matrix.check_window(r,job,ROUNDS)
        k=job[4]
        matrix.require(bins.setdefault(k,r['binary'])==r['binary'],"changed binary")
        selected.setdefault((job[1],job[2]),{}).setdefault(job[0],{})[k]=r
    matrix.require(len(set(bins.values()))==2,"same binary")
    results=list(changes(selected))
    writer=csv.DictWriter(sys.stdout,results[0].keys(),lineterminator="\n")
    writer.writeheader()
    for row in results:
        writer.writerow({key:round(v,6) if isinstance(v,float) else v for key,v in row.items()})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path)
    p.add_argument("--run",action="store_true")
    args=p.parse_args()
    if args.run:
        matrix.run(args.input.resolve(),0,20,plan,ROUNDS)
    else:
        render(report.read(args.input))
