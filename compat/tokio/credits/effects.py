"""Check useful work and the crossed implementation changes. Compute matched deltas."""
from collections import defaultdict
import argparse
import csv
import gzip
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median
import sys

from sample import CASES, FOLLOW, labels, plan, size

SOURCE = "50f229db936b630c423c5fb2b7facf7d5772fe31"
WORK = json.loads(Path(__file__).with_name("work.json").read_text())


def contrasts(group):
    if labels(group) == FOLLOW:
        return [("base", "move"), ("base", "restart"), ("base", "adapt"),
                ("restart", "adapt"), ("move", "adapt"), ("move", "restart")]
    return [("base", "move"), ("base", "driver"), ("base", "both"),
            ("driver", "both"), ("move", "both")]


def check(cond, why):
    if not cond:
        raise ValueError(why)


def read(files):
    for path in files:
        with (gzip.open if str(path).endswith(".gz") else open)(path, "rt") as f:
            yield from map(json.loads, f)


def verify(data, group, codes=None):
    codes = {} if codes is None else codes
    reps, widths = size(group)
    paired = defaultdict(lambda: defaultdict(dict))
    check(reps > 0 and reps % 4 == 0 and len(widths) == len(set(widths)), "complete orders")
    for expected, row in zip(plan(group, 0, reps, widths), data, strict=True):
        rep, case, n, _, arm = expected
        check(expected == tuple(row[k] for k in ("rep", "case", "n", "position", "variant")), "order")
        check(row["source"] == SOURCE and row["flavor"] == "probe" and row["platform"] == "linux", "source")
        check(not row["no_lifo"] and row["event_interval"] == 61, "probe settings")
        d = row["binary_sha256"]
        check(re.fullmatch("[a-f0-9]{64}", d) and codes.setdefault(arm, d) == d, "binary")
        check([row[k] for k in ("rounds", "ops", "samples", "secondary")] == WORK[case], "count")
        check(len(row["workers"]) == n and all(len(w) == 10 and min(w) >= 0 for w in row["workers"])
              and sum(w[0] for w in row["workers"]) > 0,
              "worker records")
        check(0 <= row["steal_ticks"] <= row["host_ticks"] and row["host_ticks"] > 0, "guest")
        for key in ("seconds", "cpu_ns", "wall", "user", "sys", "vol", "invol"):
            check(isfinite(row[key]) and row[key] >= 0, "process counters")
        check(min(row["seconds"], row["cpu_ns"], row["wall"]) > 0, "timing")
        for times, count in [(row["ns"], row["samples"]), (row["heavy_ns"], row["secondary"])]:
            check(len(times) == (4 if count else 0) and times == sorted(times) and
                  all(isfinite(val) and val >= 0 for val in times), "latency")
        check(row["ns"][0] <= row["p95_ns"] <= row["ns"][1], "p95")
        check(len(row["lanes"]) == (8 if case == "lanes" else 0) and
              all(v > 0 for v in row["lanes"]), "lane completion")
        paired[case, n][rep][arm] = row
    check(set(labels(group)) <= codes.keys() and len(set(codes.values())) == len(codes), "same program")
    return paired


def costs(row):
    jobs = row["ops"]
    result = dict(cpu=row["cpu_ns"] / jobs, wall=row["seconds"] * 1e9 / jobs,
                  p50=row["ns"][0], p99=row["ns"][1], p999=row["ns"][2], maximum=row["ns"][3],
                  process_user=row["user"] * 1e9 / jobs, process_sys=row["sys"] * 1e9 / jobs,
                  process_switches=row["vol"] + row["invol"], polls=sum(w[0] for w in row["workers"]),
                  parks=sum(w[3] for w in row["workers"]))
    if row["lanes"]:
        result["slowest_over_median"] = max(row["lanes"]) / median(row["lanes"])
    if row["heavy_ns"]:
        result.update(heavy_p50=row["heavy_ns"][0], heavy_p99=row["heavy_ns"][1],
                      heavy_p999=row["heavy_ns"][2])
    return result


def change(a, b):
    scale = [100 * (r / l - 1) for l, r in zip(a, b, strict=True)] if all(a) else []
    kept = [median(scale[:i] + scale[i+1:]) for i in range(len(scale))] if len(scale) > 1 else []
    return dict(pairs=len(a), before=median(a), after=median(b),
                lower=sum(r < l for l, r in zip(a, b)), higher=sum(r > l for l, r in zip(a, b)),
                pct=median(scale) if scale else "", least=min(scale) if scale else "",
                greatest=max(scale) if scale else "", skip_low=min(kept) if kept else "",
                skip_high=max(kept) if kept else "")


def summarize(data, group):
    for (case, n), trials in sorted(data.items()):
        for l, r in contrasts(group):
            rows = [(pair[l], pair[r]) for pair in trials.values()]
            values = [(costs(a), costs(b)) for a, b in rows]
            for metric in values[0][0]:
                stats = change([a[metric] for a, b in values], [b[metric] for a, b in values])
                pct = [100 * (b[metric] / a[metric] - 1)
                       for (a, b), (x, y) in zip(values, rows)
                       if a[metric] and 100 * x["steal_ticks"] <= x["host_ticks"]
                       and 100 * y["steal_ticks"] <= y["host_ticks"]]
                yield dict(case=case, workers=n, left=l, right=r, metric=metric, **stats,
                           low_steal_pairs=len(pct), low_steal_pct=median(pct) if pct else "")


def render(data, group):
    rows = list(summarize(data, group))
    w = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    w.writeheader()
    for row in rows:
        w.writerow({k: round(v, 6) if isinstance(v, float) else v for k,v in row.items()})
    checked = [r for trials in data.values() for t in trials.values() for r in t.values()]
    print(len(checked), "processes,", sum(x["ops"] for x in checked), "ops,",
          sum(x["steal_ticks"] for x in checked), "steal in", sum(x["host_ticks"] for x in checked),
          file=sys.stderr)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("group", choices=CASES)
    p.add_argument("path", type=Path, nargs="?")
    args = p.parse_args()
    archive = args.path or Path(__file__).parent / "raw" / (args.group + ".jsonl.gz")
    trials = verify(read([archive]), args.group)
    render(trials, args.group)
