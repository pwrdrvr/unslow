"""Check complete mirrored pairs and compare them to the upstream limits."""
import argparse
from collections import Counter, defaultdict
import gzip
import json
from math import isfinite
from pathlib import Path
from statistics import median

from report import check, HERE, SOURCE, table, verify_source
import screen


class Work:
    ROUNDS = json.loads((HERE / "control.json").read_text())


def validate(rows, blocks=6):
    plan = (job for rep in range(blocks) for job in screen.plan(Work, rep))
    codes = {}
    keep = []
    for observed, expected in zip(rows, plan, strict=True):
        rep, n, case, arm, flavor, pos = expected
        check(tuple(observed[k] for k in ("rep", "n", "case", "arm", "flavor", "position"))
              == expected, "control order")
        check(observed["source"] == SOURCE and observed["platform"] == "linux", "control source")
        check(not observed["no_lifo"] and observed["event_interval"] == 61, "settings")
        check(observed["variant"] == ("candidate" if arm == "remote" else "base"), "label")
        code = observed["binary_sha256"]
        check(codes.setdefault(arm, code) == code and len(bytes.fromhex(code)) == 32, "executable")
        check([observed[k] for k in ("rounds", "ops", "samples", "secondary")] ==
              Work.ROUNDS[case], "work")
        check(0 <= observed["steal_ticks"] <= observed["host_ticks"] and observed["host_ticks"] > 0,
              "host ticks")
        check(len(observed["workers"]) == n and
              all(len(w) == 10 and min(w) >= 0 for w in observed["workers"]), "workers")
        for field in ("seconds", "cpu_ns", "user", "sys", "vol", "invol", "wall"):
            check(isfinite(observed[field]) and observed[field] >= 0, "process accounting")
        check(min(observed["cpu_ns"], observed["wall"], observed["seconds"]) > 0, "clock")
        for field, count in (("ns", "samples"), ("heavy_ns", "secondary")):
            values = observed[field]
            check(len(values) == (4 if observed[count] else 0) and values == sorted(values)
                  and all(isfinite(t) and t >= 0 for t in values), "latency")
        if observed["samples"]:
            check(observed["ns"][0] <= observed["p95_ns"] <= observed["ns"][1], "p95")
        if case == "phase":
            check(0 <= observed["delayed"] <= observed["samples"], "phase count")
        if case == "lanes":
            check(len(observed["lanes"]) == 8 and min(observed["lanes"]) > 0, "reply totals")
        keep.append(observed)
    check(len(set(codes.values())) == 2, "same executable")
    return keep


def costs(row):
    count = row["ops"]
    result = dict(cpu=row["cpu_ns"] / count, wall=row["seconds"] * 1e9 / count,
                  process_user=row["user"] * 1e9 / count, process_sys=row["sys"] * 1e9 / count,
                  switches=row["vol"] + row["invol"], parks=sum(w[3] for w in row["workers"]),
                  polls=sum(w[0] for w in row["workers"]))
    for key, prefix in (("ns", ""), ("heavy_ns", "secondary_")):
        if row[key]:
            result.update({prefix + k: v for k, v in
                           zip(("p50", "p99", "p999", "max"), row[key], strict=True)})
    return result


def summary(rows):
    pairs = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        pairs[row["case"], row["n"]][row["rep"]][row["arm"]] = row
    columns = ("cpu", "wall", "p50", "p99", "p999", "max", "secondary_p99", "secondary_p999",
               "process_user", "process_sys", "switches", "parks", "polls")
    for (case, n), group in sorted(pairs.items()):
        raw = [(pair["base"], pair["remote"]) for pair in group.values()]
        values = [(costs(a), costs(b)) for a, b in raw]
        result = dict(case=case, workers=n, pairs=len(raw), ops=raw[0][0]["ops"])
        for field in columns:
            changes = [100 * (b[field] / a[field] - 1) for a, b in values if a.get(field)]
            result[field + "_pct"] = round(median(changes), 4) if len(changes) == len(raw) else ""
        for field in ("cpu", "wall", "p50", "p99", "p999"):
            result[field + "_lower"] = (sum(b[field] < a[field] for a, b in values)
                                        if field in values[0][0] else "")
        quiet = [100 * (b["cpu_ns"] / a["cpu_ns"] - 1) for a, b in raw
                 if all(100 * r["steal_ticks"] <= r["host_ticks"] for r in (a, b))]
        yield dict(**result, low_steal_pairs=len(quiet),
                   low_steal_cpu_pct=round(median(quiet), 4) if quiet else "")


def evaluate(rows, upstream):
    verify_source(upstream)
    import gate
    import matrix
    expected = {k: [v, *matrix.expected(k, v)] for k, v in matrix.ROUNDS.items()}
    check(list(expected.items()) == list(Work.ROUNDS.items()), "wrong upstream inventory")
    states = Counter()
    for decision in gate.evaluate(rows, workers=(1, 4, 8), reject_zero_times=True):
        state, case, n, metric, count, mid, low, high, limit = decision
        if state == "MISSING":
            check(case in matrix.CRITERION, "missing scheduler pair")
            continue
        check(count == 6 and case in matrix.ROUNDS, "gate counts")
        states[state] += 1
        yield dict(state=state, case=case, workers=n, metric=metric, pairs=count,
                   median=mid, lower=low, upper=high, limit=limit)
    print("scheduler limits", dict(states))


def run(root, save, upstream):
    with gzip.open(root / "controls.jsonl.gz", "rt") as f:
        rows = validate(map(json.loads, f))
    print(len(rows), "processes,", sum(x["ops"] for x in rows), "work units,",
          sum(x["steal_ticks"] for x in rows), "steal in", sum(x["host_ticks"] for x in rows),
          "machine ticks")
    outputs = {"controls.csv": summary(rows)}
    if upstream:
        outputs["limits.csv"] = evaluate(rows, upstream)
    for filename, items in outputs.items():
        data = table(items)
        if save:
            (root / filename).write_bytes(data)
        else:
            check(data == (root / filename).read_bytes(), filename)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--directory", type=Path, default=HERE)
    p.add_argument("--write", action="store_true")
    p.add_argument("--upstream", type=Path, help="verified upstream source tree with benches/scheduler")
    args = p.parse_args()
    run(args.directory, args.write, args.upstream)
