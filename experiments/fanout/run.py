"""Run the unchanged control and an instrumented copy in balanced blocks."""
import argparse
from collections import defaultdict
import csv
import gzip
import itertools
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bench import ENGINES, host_ticks, host_delta, require, validate_row

WIDTHS = (8, 9, 10, 16)
JOBS = 262144
CLIENTS = 32
ROUNDS = 24


def plan():
    r = random.Random(261227)
    orders = list(itertools.permutations(ENGINES))
    r.shuffle(orders)
    for block, engines in enumerate(orders):
        cells = list(itertools.product(("pinned", "open"), WIDTHS))
        r.shuffle(cells)
        for affinity, width in cells:
            for mode in (("compare", "order") if block % 2 == 0 else ("order", "compare")):
                for position, engine in enumerate(engines):
                    yield dict(block=str(block), affinity=affinity, width=str(width),
                               mode=mode, position=str(position), engine=engine)


def verify(row, case):
    require(all(row[k] == v for k, v in case.items()), "unexpected order")
    shape = ("fanout", JOBS, CLIENTS, int(case["width"]), ROUNDS)
    validate_row(row, "fanout", 1, case["engine"], JOBS, profiles={"fanout": shape})
    if case["mode"] == "compare":
        require(not row.get("tail_n"), "control includes extra instrumentation")
        return
    for field in ("start", "finish", "seen", "lag", "earlier", "ahead", "behind"):
        values = [int(row[field + "_" + k]) for k in ("50", "99", "999", "max")]
        require(values == sorted(values) and values[0] >= 0, "invalid diagnostic quantile")
    for p in ("50", "99", "999", "max"):
        seen = int(row["seen_" + p])
        require(int(row["start_" + p]) <= int(row["finish_" + p]) <= seen
                <= int(row[("p" + p if p != "max" else p) + "_ns"]),
                "timestamp order or wrong comparator")
        require(int(row["earlier_" + p]) <= int(row["lag_" + p]) <= seen, "lag order")
    n = (JOBS + 999) // 1000
    parts = [int(row[k]) for k in ("finish_half", "earlier_half", "other")]
    require(min(parts) >= 0 and sum(parts) == int(row["tail_n"]) == n, "tail count")
    require(int(row["overflows"]) >= 0, "overflow counter")
    if case["engine"] != "tokio":
        require(row["overflows"] == "0", "only stock queue spills are measured")


def inspect_tail(case, row, lines):
    entries = list(csv.DictReader(lines))
    require(len(entries) == int(row["tail_n"]), "bad tail length")
    width = int(case["width"])
    seen = set()
    durations = []
    finish_half = earlier_half = 0
    for raw in entries:
        item = {k: int(v) for k, v in raw.items()}
        client, slot, wave = item["client"], item["slot"], item["wave"]
        key = (client, wave, slot)
        require(0 <= client < CLIENTS and 0 <= slot < width and wave >= 0 and
                (wave * width + slot) * CLIENTS + client < JOBS and key not in seen, "bad index")
        seen.add(key)
        a, b, c, d = [item[k + "_ns"] for k in ("issued", "entered", "finished", "observed")]
        require(0 <= a <= b <= c <= d <= int(row["wall_ns"]), "bad tail order")
        require(0 <= item["earlier_ns"] <= d - c, "bad earlier sibling")
        if not slot:
            require(not item["earlier_ns"], "first child cannot wait for an earlier sibling")
        finish_half += (c - a) * 2 >= d - a
        earlier_half += item["earlier_ns"] * 2 > d - a
        durations.append(d - a)
    require(sorted(durations, reverse=True) == durations and durations[0] == int(row["seen_max"])
            and durations[-1] == int(row["seen_999"]), "wrong tail selection")
    require(finish_half == int(row["finish_half"]) and earlier_half == int(row["earlier_half"]),
            "wrong tail attribution")
    return entries


def witnesses(entries):
    """Prove a lower bound using only the retained earlier siblings."""
    prev = {}
    confirmed = classified = 0
    for child in sorted(entries, key=lambda e: int(e["slot"])):
        k = child["client"], child["wave"]
        start, done, seen = [int(child[f + "_ns"]) for f in ("issued", "finished", "observed")]
        lag = int(child["earlier_ns"])
        finish, observed = prev.get(k, (0, 0))
        require(observed <= seen and finish <= done + lag, "contradictory earlier sibling")
        confirmed += 2 * (finish - done) > seen - start
        classified += 2 * lag > seen - start
        prev[k] = max(finish, done), seen
    return classified, confirmed


def run(out, control, diagnostic, cpu):
    with tempfile.TemporaryDirectory() as tmp, out.open("x", newline="") as f, \
            gzip.open(out.with_suffix(".tails.csv.gz"), "xt", newline="") as trace:
        writer = log = None
        for i, case in enumerate(plan()):
            env = os.environ.copy()
            env.pop("FANOUT_ALL", None)
            path = Path(tmp) / f"{i}.csv"
            env["FANOUT_TRACE"] = str(path)
            check = case["mode"] == "order"
            args = [str((diagnostic if check else control).resolve()), case["engine"],
                    "fanout", "1", str(JOBS), str(CLIENTS), case["width"], str(ROUNDS)]
            if case["affinity"] == "pinned":
                args = ["taskset", "-c", str(cpu)] + args
            before = host_ticks()
            output = subprocess.check_output(args, env=env, text=True, timeout=30)
            delta = host_delta(before, host_ticks())
            lines = output.splitlines()
            require(len(lines) == (4 if check else 2), "unexpected output")
            measured, = csv.DictReader(lines[-2:])
            diag, = csv.DictReader(lines[:2]) if check else [{}]
            row = {**case, **measured, **delta, **diag}
            verify(row, case)
            if check:
                for child in inspect_tail(case, row, path.read_text().splitlines()):
                    if log is None:
                        log = csv.DictWriter(trace, list(case) + list(child), lineterminator="\n")
                        log.writeheader()
                    log.writerow({**case, **child})
            if writer is None:
                columns = [f"{m}_{p}" for m in ("start", "finish", "seen", "lag", "earlier",
                                                "ahead", "behind") for p in ("50", "99", "999", "max")]
                keys = list({**case, **measured, **delta}) + ["overflows", "crossed"] + columns
                keys += ["tail_n", "finish_half", "earlier_half", "other"]
                writer = csv.DictWriter(f, keys, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def read_cells(path):
    cells = defaultdict(list)
    with path.open() as f, gzip.open(path.with_suffix(".tails.csv.gz"), "rt") as traces:
        data = csv.DictReader(traces)
        for case, row in zip(plan(), csv.DictReader(f), strict=True):
            verify(row, case)
            if case["mode"] == "order":
                tail = list(itertools.islice(data, int(row["tail_n"])))
                require(all(all(r[k] == v for k, v in case.items()) for r in tail), "wrong trace")
                columns = [x for x in data.fieldnames if x not in case]
                observed = inspect_tail(case, row, [",".join(columns)] +
                                        [",".join(r[c] for c in columns) for r in tail])
                _, row["witnessed"] = witnesses(observed)
            cells[tuple(row[k] for k in ("affinity", "width", "mode", "engine"))].append(row)
        require(not list(data), "unmatched traces")
    return cells


def overlap(path):
    cells = read_cells(path)
    output = csv.writer(sys.stdout, lineterminator="\n")
    output.writerow(["affinity", "width", "engine", "records", "earlier_half", "witnessed"])
    for aff, width, engine in itertools.product(("pinned", "open"), WIDTHS, ENGINES):
        rows = cells[aff, str(width), "order", engine]
        output.writerow([aff, width, engine,
                         *(sum(int(r[k]) for r in rows) for k in ("tail_n", "earlier_half", "witnessed"))])


def report(path):
    cells = read_cells(path)
    fields = ["cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns", "max_ns", "overflows", "crossed",
              "finish_99", "finish_999", "lag_99", "lag_999", "ahead_99", "ahead_999",
              "behind_99", "behind_999", "finish_half", "earlier_half", "other"]
    output = csv.writer(sys.stdout, lineterminator="\n")
    output.writerow(["affinity", "width", "mode", "engine", "n", "steal_windows", *fields])
    for key, rows in sorted(cells.items(), key=lambda x: (x[0][0], int(x[0][1]), *x[0][2:])):
        def median(k):
            return round(statistics.median(float(r[k]) for r in rows), 3) if rows[0][k] else ""
        output.writerow([*key, len(rows), sum(int(r["steal_ticks"]) > 0 for r in rows),
                         *(median(name) for name in fields)])


def effects(path):
    cells = read_cells(path)
    output = csv.writer(sys.stdout, lineterminator="\n")
    output.writerow(["affinity", "width", "vs_tokio", "metric", "pairs",
                     "median_change_pct", "min_pct", "max_pct", "favorable"])
    for aff, width, arm in itertools.product(("pinned", "open"), WIDTHS, ENGINES[1:]):
        group = aff, str(width), "compare"
        stock = cells[group + ("tokio",)]
        test = cells[group + (arm,)]
        for name in ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns"):
            changes = []
            for a, b in zip(stock, test, strict=True):
                require(a["block"] == b["block"], "unpaired process")
                changes.append(100 * (float(b[name]) / float(a[name]) - 1))
            favorable = sum((v > 0 if name == "jobs_sec" else v < 0) for v in changes)
            output.writerow([aff, width, arm, name, len(changes), round(statistics.median(changes), 3),
                             round(min(changes), 3), round(max(changes), 3), favorable])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--collect", nargs=2, type=Path, metavar=("CONTROL", "ORDER"))
    p.add_argument("--cpu", default=0, type=int)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--effects", action="store_true")
    modes.add_argument("--overlap", action="store_true")
    args = p.parse_args()
    if args.collect:
        run(args.data, *args.collect, args.cpu)
    (overlap if args.overlap else effects if args.effects else report)(args.data)
