"""Whole-process CPU and scheduling costs alongside timed application measurements."""
from collections import defaultdict
import csv
import math
from pathlib import Path
from statistics import median
import sys

from report import read, require
from study import programs
from stage import REV

SHAPES = {"probes": (32, (1, 2, 4, 12), 6), "focused": (2, (1, 2, 4, 12), 6),
          "http": (8, (1, 4, 12), 12)}


def stats(r, service):
    n = r["count" if service else "ops"]
    duration = r["elapsed_ns"] / 1e9 if service else r["seconds"]
    for k in ("cpu_ns", "wall"):
        require(0 < r[k] < math.inf, "cost")
    require(0 < n and 0 < duration < math.inf and r["platform"] == "linux", "work")
    require(all(math.isfinite(r[k]) and r[k] >= 0 for k in ("user","sys","vol","invol")),
            "process accounting")
    require(0 <= r["steal_ticks"] <= r["host_ticks"], "guest CPU interval")
    row = dict(timed_cpu_ns_op=r["cpu_ns"] / n, elapsed_ms=duration * 1000, rate=n/duration,
               process_user_ms=r["user"]*1000, process_system_ms=r["sys"]*1000,
               process_voluntary=r["vol"], process_involuntary=r["invol"])
    if service:
        user, system, voluntary, involuntary = r["usage"]
        require(min(user, system, voluntary, involuntary) >= 0, "service counters")
        row.update(server_user_ms=user/1000, server_system_ms=system/1000,
                   server_voluntary=voluntary, server_involuntary=involuntary,
                   client_cpu_ns_op=r["driver_cpu_ns"]/n, p99_ns=r["p99_ns"], p999_ns=r["p999"])
    elif r["samples"]:
        row.update(p99_ns=r["ns"][1], p999_ns=r["ns"][2])
    if r["case"] == "lanes":
        ranks = sorted(r["lanes"])
        require(len(ranks) == 8 and ranks[0] > 0, "pair times")
        row.update(slowest_ms=ranks[-1] / 1e6, second_ms=ranks[-2] / 1e6,
                   slowest_over_median=ranks[-1] / median(ranks),
                   slow_pairs=sum(t > 2*median(ranks) for t in ranks))
    return row


def account(suite, rows, codes, shape):
    count, widths, blocks = shape
    cells = defaultdict(dict)
    service = suite == "http"
    app = "http" if service else "probes"
    labels = {"base": "stock", "candidate": "owner"}
    for r in rows:
        n = r["workers" if service else "n"]
        key = r["case"] + (f'/{r["rate"]}/{r["lanes"]}' if service else "")
        arm, rep = labels[r["variant"]], r["rep"]
        require(n in widths and rep in range(blocks), "plan")
        require((arm, rep) not in cells[key, n], "duplicate process")
        require(r["source"] == REV and r["binary_sha256"] == codes[app, arm], "executable")
        if service:
            require(r["client_sha256"] == codes[app, "stock"] and not r["smoke"], "client")
        cells[key,n][arm,rep] = r
    names = set(x for x,n in cells)
    require(len(names) == count and len(cells)==count*len(widths), "incomplete plan")
    for (case,n), pairs in sorted(cells.items()):
        require(len(pairs) == blocks*2, "missing arm")
        for i in range(blocks):
            a,b = (pairs[x,i] for x in ("stock","owner"))
            require({a["position"], b["position"]} == {0,1}, "position")
            if service:
                require(a["count"] == b["count"], "responses")
            else:
                fields = ("ops","rounds","samples","secondary")
                require(all(a[k] == b[k] for k in fields), "jobs")
        for arm in ("stock", "owner"):
            group = [pairs[arm,i] for i in range(blocks)]
            require(sum(r["position"] for r in group) == blocks//2, "unbalanced")
            jobs = {r["count" if service else "ops"] for r in group}
            require(len(jobs) == 1, "work count changed")
            samples = [stats(r, service) for r in group]
            require(all(sample.keys() == samples[0].keys() for sample in samples), "samples")
            yield dict(suite=suite, case=case, workers=n, program=arm, launches=blocks, jobs=jobs.pop(),
                       **{k:round(median(s[k] for s in samples), 4) for k in samples[0]},
                       positive_steal_windows=sum(r["steal_ticks"] > 0 for r in group),
                       steal_ticks=sum(r["steal_ticks"] for r in group),
                       host_ticks=sum(r["host_ticks"] for r in group))


def main(folder):
    codes = programs(read(folder / "links.jsonl.gz"))
    rows = [r for suite, shape in SHAPES.items() for r in account(
        suite, read(folder / f"{suite}.jsonl.gz"), codes, shape)]
    columns = dict.fromkeys(k for row in rows for k in row)
    w = csv.DictWriter(sys.stdout,fieldnames=list(columns),lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
