"""Compare coordinator sampling under a runtime switch or isolated builds, with a CPU mask."""
import csv
import hashlib
import itertools
import os
from pathlib import Path
import random
import subprocess
import sys
import time

BASE_FIELDS = "shape n mult jobs checksum wall_ns user_us sys_us switches voluntary involuntary mach unix checks spawns polls moves stalls handoffs parks samples".split()
COUNTERS = "threshold armed_at_start recalls_at_start armed recalls".split()
FIELDS = ["block", "position", "arm", "gap_us", "binary", *BASE_FIELDS, *COUNTERS, "steal", "ticks"]
ARMS = ("off", "four", "six")
INTS = {name:str(n) for name,n in zip(ARMS,(0,8,12))}
GAPS = (0, 2_000, 3_750, 4_250, 6_250, 10_000)


def plan(mode, first, count):
    rng = random.Random(261295)
    if mode not in ("switch", "boundary", "build", "charge"):
        raise ValueError(mode)
    diagnostic = mode in ("switch", "boundary")
    orders = list(itertools.permutations(ARMS if diagnostic else ("normal","wait")))
    for block in range(first+count):
        if mode == "boundary":
            jobs = [("late", n, m, gap) for n,m in ((4,1),(4,4),(8,1)) for gap in GAPS]
        elif mode == "charge":
            jobs = [(shape,n,m,0) for n,m in ((4,1),(8,1)) for shape in ("light","slots","waves")]
        else:
            jobs = [(shape,n,m,gap) for n,m in ((1,1),(1,4),(4,1),(4,4),(8,1),(8,4))
                    for shape in ("idle","hold","light","slots","waves","compute","late")
                    for gap in ((10_000,) if shape=="late" else (0,))
                    if not (shape=="late" and n*m==1)]
        indexed = list(enumerate(jobs))
        rng.shuffle(indexed)
        if block < first:
            continue
        for i, job in indexed:
            for position, arm in enumerate(orders[(block+i)%len(orders)]):
                yield block, position, arm, *job


def stat():
    with open("/proc/stat") as f:
        ticks = list(map(int, f.readline().split()[1:9]))
    return ticks[7], sum(ticks)


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def collect(root, mode, first, count):
    writer = csv.DictWriter(sys.stdout, FIELDS, lineterminator="\n")
    writer.writeheader()
    binaries = {key: root/key/"target/release/examples/coordinator" for key in ("normal","wait","probe")}
    digests = {key:hashlib.sha256(file.read_bytes()).hexdigest() for key,file in binaries.items()}
    check(len(set(digests.values())) == 3, "different binaries expected")
    anything = {}
    started = time.monotonic()
    for b,p,arm,shape,n,m,gap in plan(mode,first,count):
        flavor = "probe" if arm in ARMS else arm
        env=dict(os.environ, UNSLOW_STUDY_GAP=str(gap))
        if flavor == "probe":
            env["UNSLOW_STUDY_THRESHOLD"]=INTS[arm]
        cmd=["taskset","-c",f"0-{n-1}",binaries[flavor],shape,str(n),str(m)]
        start=stat()
        text = subprocess.check_output(cmd, env=env, text=True, timeout=15)
        end=stat()
        fields,=csv.reader(text.splitlines())
        row = dict(zip(BASE_FIELDS + (COUNTERS if arm in ARMS else []),fields,strict=True))
        check((row["shape"],int(row["n"]),int(row["mult"]))==(shape,n,m),"configuration")
        check(int(row["switches"])==int(row["voluntary"])+int(row["involuntary"]),"switches")
        check(anything.setdefault((shape,n),row["checksum"])==row["checksum"], "checksum")
        check(row.get("threshold")==INTS.get(arm),"threshold")
        writer.writerow(dict(row,block=b,position=p,arm=arm,gap_us=gap,binary=digests[flavor],
                             steal=end[0]-start[0],ticks=end[1]-start[1]))
        sys.stdout.flush()
    print(mode, first, count, round(time.monotonic()-started, 2), "seconds", file=sys.stderr)


if __name__=="__main__":
    collect(Path(sys.argv[1]),sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))
