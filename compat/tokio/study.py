"""Verify the acquisition plan before applying the pinned scheduler and service gates."""
import argparse
from collections import Counter, defaultdict
import csv
from itertools import chain
import math
from pathlib import Path
from statistics import median
import sys

from compare import plan
from report import read, require
from stage import REV, sources

# Acquire at most two probe widths in each batch. Both width lists begin
# at even indices in matrix.WORKERS, preserving upstream AB/BA order.
WIDTHS = ((1, 2), (4, 12))
SEED = 8852


def schedule(matrix, service, suite, blocks):
    if suite == "probes":
        require(sum(WIDTHS, ()) == tuple(matrix.WORKERS), "worker plan")
        yield from chain.from_iterable(plan(suite, widths, list(matrix.ROUNDS), blocks, 0, SEED)
                                       for widths in WIDTHS)
    elif suite == "criterion":
        for rep, n, _, arm, mode, position in plan(suite, [4], ["scheduler"], blocks, 0, SEED):
            for case in matrix.CRITERION:
                yield rep, n, case, arm, mode, position
    elif suite == "http":
        yield from plan(suite, service.WORKERS, service.CASES, blocks, 0, SEED)
    elif suite == "focused":
        yield from plan("probes", matrix.WORKERS, list(matrix.FOCUSED), blocks, 0, SEED)
    else:
        raise ValueError(suite)


def programs(links):
    result = {}
    names = dict(scheduler_probe="probes", scheduler_service="http", rt_multi_threaded="criterion")
    for row in links:
        if row["group"] == "scheduler" and row["target"] in names:
            key = names[row["target"]], row["arm"]
            require(key not in result and row["status"] == "linked", "program")
            result[key] = row["binary_sha256"]
    require(len(result) == len(set(result.values())) == 6, "need six distinct binaries")
    return result


def verify(matrix, service, gate, codes, suite, blocks, data):
    processes = []
    rows = []
    for job, d in zip(schedule(matrix, service, suite, blocks), data, strict=True):
        rep, n, case, arm, mode, pos = job
        variant = "base" if arm == "stock" else "candidate"
        require((d["rep"], d["position"], d["variant"], d["flavor"]) == (rep, pos, variant, mode),
                f"process order {job}")
        program = "probes" if suite == "focused" else suite
        require((d["source"], d["binary_sha256"]) == (REV, codes[program, arm]), "source or link")
        require(d["platform"] == "linux" and 0 <= d["steal_ticks"] <= d["host_ticks"]
                and all(math.isfinite(d[k]) and d[k] >= 0 for k in ("vol", "invol", "user", "sys"))
                and 0 < d["wall"] < math.inf, "process accounting")
        if suite == "http":
            require((d["case"], d["rate"], d["lanes"]) == case and d["workers"] == n
                    and not d["smoke"] and d["client_sha256"] == codes["http", "stock"],
                    "HTTP plan or client")
            service.costs(d)
            workers, ready, remote = d["runtime"]
            require(len(workers) == n and all(len(row) == 7 and min(row) >= 0 for row in workers)
                    and min(ready, remote) >= 0
                    and {"driver_cpu_ns", "p95_ns", "p999", "usage"} <= d.keys(),
                    "server summary")
        else:
            require((d["case"], d["n"]) == (case, n), "probe or Criterion plan")
            if suite in ("probes", "focused"):
                rounds = matrix.FOCUSED if suite == "focused" else matrix.ROUNDS
                require(not d["no_lifo"] and d["rounds"] == rounds[case]
                        and d["event_interval"] == 61 and d["cpu_ns"] > 0, "probe settings")
                require(case != "paced" or d["transport"] == "uds", "transport")
            else:
                require(not d["quick"], "quick Criterion")
            if suite == "focused":
                require((d["ops"], d["samples"], d["secondary"]) == matrix.expected(case, d["rounds"])
                        and len(d["ns"]) == 4 and d["ns"] == sorted(d["ns"])
                        and len(d["workers"]) == n and d["seconds"] > 0 and min(d["ns"]) > 0,
                        "focused work or latency")
            else:
                gate.metrics(d)
        rows.append(d)
        if suite == "criterion" and case != matrix.CRITERION[0]:
            require(all(d[k] == processes[-1][k] for k in
                        ("wall", "user", "sys", "vol", "invol", "host_ticks", "steal_ticks")),
                    "Criterion estimates must share one process window")
        else:
            processes.append(d)
    return rows, processes


def focused(rows):
    """Summarize separately. These two cases have no upstream gate."""
    pairs = defaultdict(dict)
    for row in rows:
        key = (row["case"], row["n"], row["rep"])
        pairs[key][row["variant"]] = {
            "cpu_ns/op": row["cpu_ns"] / row["ops"],
            "ops/s": row["ops"] / row["seconds"],
            "p50_ns": row["ns"][0], "p99_ns": row["ns"][1], "p999_ns": row["ns"][2],
        }
    groups = defaultdict(list)
    for (case, n, _), pair in pairs.items():
        for name, a in pair["base"].items():
            b = pair["candidate"][name]
            groups[case, n, name].append((a, b, 100 * (b / a - 1)))
    for (case, n, label), values in sorted(groups.items()):
        a, b, changes = zip(*values)
        yield dict(case=case, workers=n, metric=label, pairs=len(changes),
                   stock=round(median(a), 6), unslow=round(median(b), 6),
                   paired_change=round(median(changes), 6), low=round(min(changes), 6),
                   high=round(max(changes), 6))


def decisions(matrix, service, gate, jobs, blocks, http_blocks):
    probes, criteria, http = jobs["probes"], jobs["criterion"], jobs["http"]
    medians = defaultdict(list)
    for d in probes + criteria:
        for key, (cost, _, _, _) in gate.metrics(d).items():
            medians[d["case"], d["n"], key, d["variant"]].append(cost)
    for state, case, n, label, count, middle, low, high, limit in gate.evaluate(
            probes + criteria, reject_zero_times=True):
        require(count == blocks and state != "MISSING", "gate")
        a, b = (median(medians[case, n, label, v]) for v in ("base", "candidate"))
        suite = "criterion" if case in matrix.CRITERION else "probes"
        yield record(suite, case, n, label, count, a, b, middle, low, high, limit, state)
    for name, rate, lanes, n, metric, count, a, b, middle, low, high, limit, state in service.report(
            http, http_blocks):
        yield record("http", f"{name}/{rate}/{lanes}", n, metric, count, a, b,
                     middle, low, high, limit, state)


def record(suite, case, n, label, count, a, b, middle, low, high, limit, state):
    # Supplemental two-sided description. 'WITHIN' by itself includes both
    # speedups and every result whose upper bound is under the regression cap.
    direction = "open"
    if state == "WITHIN":
        direction = "gain" if high <= -limit else "inside" if low >= -limit else "within"
    if state == "REGRESSION":
        direction = "loss"
    def show(v):
        return round(v, 6) if v is not None else ""
    return dict(suite=suite, case=case, workers=n, metric=label, pairs=count,
                stock=show(a), unslow=show(b), paired_change=show(middle), low=show(low),
                high=show(high), budget=show(limit), status=state, direction=direction)


def grouped(data):
    cells = defaultdict(dict)
    for row in data:
        key = row["suite"], row["case"], row["workers"]
        metric = row["metric"]
        require(metric not in cells[key], "duplicate metric")
        cells[key][metric] = row
    for (suite, case, n), metrics in sorted(cells.items()):
        states = Counter(m["status"] for m in metrics.values())
        flag = ("regression" if states["REGRESSION"] else "within"
                if states["WITHIN"] == len(metrics) else "open")
        result = dict(suite=suite, case=case, workers=n, disposition=flag,
                      within=states["WITHIN"], regression=states["REGRESSION"],
                      open=len(metrics) - states["WITHIN"] - states["REGRESSION"])
        joint = ("cpu_ns/op", "wall_ns/op")
        result["cpu_and_wall_gain"] = (int(all(metrics[k]["direction"] == "gain" for k in joint))
                                       if all(k in metrics for k in joint) else "")
        for name, key in (("cpu", "cpu_ns/op"), ("wall", "wall_ns/op"),
                          ("p99", "p99_ns"), ("p999", "p999_ns"),
                          ("criterion", "criterion_ns")):
            result[name + "_change"] = metrics.get(key, {}).get("paired_change", "")
        result["over_budget"] = " ".join(k for k, m in metrics.items() if m["status"] == "REGRESSION")
        result["gains"] = " ".join(k for k, m in metrics.items() if m["direction"] == "gain")
        yield result


def write(path, rows):
    with path.open("x", newline="") as f:
        output = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        output.writeheader()
        output.writerows(rows)


def run(source, inputs, out, blocks, http_blocks, include_focus=False):
    require(blocks > 0 and not blocks % 2, "balanced process order")
    require(http_blocks > 0 and not http_blocks % 2, "balanced service order")
    list(sources(source))
    sys.path.insert(0, str(source / "benches/scheduler"))
    import matrix
    import service
    import gate

    codes = programs(read(inputs / "links.jsonl.gz"))
    groups = {}
    counts = {}
    for suite in ("probes", "criterion", "http"):
        count = http_blocks if suite == "http" else blocks
        rows, processes = verify(matrix, service, gate, codes, suite, count,
                                 read(inputs / (suite + ".jsonl.gz")))
        groups[suite] = rows
        counts[suite] = (len(processes), sum(r["steal_ticks"] > 0 for r in processes),
                         sum(r["steal_ticks"] for r in processes), sum(r["host_ticks"] for r in processes))
    metrics = list(decisions(matrix, service, gate, groups, blocks, http_blocks))
    cells = list(grouped(metrics))
    for suite in groups:
        print(suite, "processes, affected, steal ticks, ticks", counts[suite])
        for rows, key in ((metrics, "status"), (cells, "disposition")):
            print(" ", Counter(r[key] for r in rows if r["suite"] == suite))
    out.mkdir(parents=True)
    write(out / "gate.csv", metrics)
    write(out / "cells.csv", cells)
    if include_focus:
        rows, _ = verify(matrix, service, gate, codes, "focused", blocks,
                         read(inputs / "focused.jsonl.gz"))
        write(out / "focused.csv", list(focused(rows)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="the verified source folder in the staged tree")
    parser.add_argument("inputs", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--blocks", type=int, default=6)
    parser.add_argument("--http-blocks", type=int, default=12)
    parser.add_argument("--focused", action="store_true", help="also check dispatch and four")
    args = parser.parse_args()
    run(args.source.resolve(), args.inputs.resolve(), args.out,
        args.blocks, args.http_blocks, args.focused)
