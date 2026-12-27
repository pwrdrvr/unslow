"""Describe raw paired costs across the measured guest windows. No changes to the gates."""
from collections import defaultdict
import csv
from statistics import median
import sys

from repeat import HERE, LAB, inventory, report, require, study

PROFILES = {"probes": (128, 6), "http": (24, 12), "focused": (8, 6)}
FILTERS = ("all", "at_most_1pct", "zero_ticks")
COLS = ("cpu", "wall", "p50", "p99", "p999", "combined_cpu")


def setting(suite, r):
    if suite == "http":
        return f"{r['case']}/{r['rate']}/{r['lanes']}", r["workers"]
    return r["case"], r["n"]


def costs(suite, r):
    if suite == "http":
        count = r["count"]
        return {"cpu": r["cpu_ns"] / count, "wall": r["elapsed_ns"] / count,
                "combined_cpu": (r["cpu_ns"] + r["driver_cpu_ns"]) / count,
                "p50": r["p50_ns"], "p99": r["p99_ns"], "p999": r["p999"]}
    values = {"cpu": r["cpu_ns"] / r["ops"]}
    if r["case"] != "idle":
        values.update(wall=r["seconds"] * 1e9 / r["ops"],
                      p50=r["ns"][0], p99=r["ns"][1], p999=r["ns"][2])
    return values


def sample(suite, left, right):
    """Return the two *whole guest* measurements beside the timed application deltas."""
    require(left["position"] in (0, 1) and right["position"] == 1-left["position"], "positions")
    for k in ("ops", "samples", "secondary", "rounds") if suite != "http" else ("count",):
        require(left[k] == right[k], "unmatched useful work")
    windows = []
    for r in (left, right):
        require(r["host_ticks"] > 0 and 0 <= r["steal_ticks"] <= r["host_ticks"], "counters")
        windows.append((r["steal_ticks"], r["host_ticks"]))
    a, b = costs(suite, left), costs(suite, right)
    require(a.keys() == b.keys() and all(a[k] > 0 and b[k] > 0 for k in a), "costs")
    return (left["position"], windows, {k: (b[k] / a[k] - 1) * 100 for k in a})


def paired(suite, data, codes, count, reps):
    program = "probes" if suite == "focused" else suite
    groups = defaultdict(dict)
    for r in data:
        variant = r["variant"]
        require(variant in {"candidate", "base"} and r["source"] == study.REV, "arm or source")
        code = codes[program, "stock" if variant == "base" else "owner"]
        require(r["binary_sha256"] == code, "link")
        if suite == "http":
            require(r["client_sha256"] == codes["http", "stock"], "client")
        group = groups[setting(suite, r)]
        key = r["rep"], variant
        require(key not in group, "duplicate window")
        group[key] = r
    require(len(groups) == count, "settings")
    for key, group in sorted(groups.items()):
        expected = {(i, v) for i in range(reps) for v in ("base", "candidate")}
        require(group.keys() == expected, "partial pairs")
        values = [sample(suite, group[i, "base"], group[i, "candidate"]) for i in range(reps)]
        require(sum(v[0] for v in values) == reps // 2, "unbalanced order")
        yield key, values


def selected(key, values):
    for position, windows, diffs in values:
        if key == "zero_ticks" and any(n for n, _ in windows):
            continue
        if key == "at_most_1pct" and any(100*n > total for n, total in windows):
            continue
        yield position, windows, diffs


def describe(name, suite, case, workers, key, rows):
    pairs = len(rows)
    result = dict(run=name, suite=suite, case=case, workers=workers, subset=key,
                  pairs=pairs, stock_first=sum(p == 0 for p, _, _ in rows),
                  steal_ticks=sum(n for _, windows, _ in rows for n, _ in windows),
                  host_ticks=sum(total for _, windows, _ in rows for _, total in windows))
    for metric in COLS:
        changes = [d[metric] for _, _, d in rows if metric in d]
        require(len(changes) in (0, pairs), "missing costs")
        result[metric + "_change_pct"] = round(median(changes), 6) if changes else ""
    if pairs and "wall" in rows[0][2]:
        result["cpu_wall_pairs_at_least_5pct_lower"] = sum(
            d["cpu"] <= -5 and d["wall"] <= -5 for _, _, d in rows)
    else:
        result["cpu_wall_pairs_at_least_5pct_lower"] = ""
    return result


def inspect(name, directory):
    binaries = study.programs(report.read(directory / "links.jsonl.gz"))
    for suite, (count, reps) in PROFILES.items():
        rows = report.read(directory / f"{suite}.jsonl.gz")
        for (case, n), values in paired(suite, rows, binaries, count, reps):
            for key in FILTERS:
                yield describe(name, suite, case, n, key, list(selected(key, values)))


def render():
    result = []
    for name, path in (("original", LAB), ("repeat", HERE)):
        inventory(path / "results")
        result.extend(inspect(name, path / "results"))
    writer = csv.DictWriter(sys.stdout, fieldnames=result[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(result)


if __name__ == "__main__":
    render()
