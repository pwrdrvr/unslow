"""Render the entire frozen gate without the source checkout. No timings are combined across cases."""
import argparse
from collections import Counter, defaultdict
import csv
import math
from pathlib import Path

from report import require


WIDTHS = {"probes": (1, 2, 4, 12), "criterion": (4,), "http": (1, 4, 12)}
CASES = {"probes": 32, "criterion": 7, "http": 8}
METRICS = {"probes": 660, "criterion": 7, "http": 96}
KEYS = {"cpu_ns/op": "CPU", "wall_ns/op": "Wall", "p99_ns": "p99", "p999_ns": "p99.9",
        "criterion_ns": "Time"}
DIRECTIONS = {"REGRESSION": {"loss"}, "WITHIN": {"gain", "within", "inside"},
              "INCONCLUSIVE": {"open"}, "UNRESOLVED": {"open"}}


def check(row):
    require(row["direction"] in DIRECTIONS[row["status"]], "inconsistent decision")
    require(int(row["pairs"]) == (12 if row["suite"] == "http" else 6), "wrong pair count")
    if row["status"] == "UNRESOLVED":
        require(row["paired_change"] == row["budget"] == "", "unresolved result")
        return
    a, change, b = [float(row[k]) for k in ("low", "paired_change", "high")]
    cap = float(row["budget"])
    require(all(math.isfinite(x) for x in (a, change, b, cap)) and a <= change <= b and cap > 0,
            "invalid result interval")
    # Changes in the CSV are rounded to six places. Allow equality at the boundary.
    if row["direction"] == "loss":
        require(a >= cap, "loss interval")
    if row["status"] == "WITHIN":
        require(b <= cap, "upper bound")
    if row["direction"] == "gain":
        require(b <= -cap, "gain interval")
    if row["direction"] == "inside":
        require(a >= -cap, "lower bound")


def cells(rows):
    grouped = defaultdict(lambda: defaultdict(dict))
    counters = defaultdict(Counter)
    for row in rows:
        check(row)
        suite = row["suite"]
        n = int(row["workers"])
        require(n in WIDTHS[suite], "unexpected worker count")
        cell = grouped[suite][row["case"], n]
        label = row["metric"]
        require(label not in cell, "duplicate metric")
        cell[label] = row
        counters[suite][row["direction"]] += 1
    for suite, widths in WIDTHS.items():
        cases = {k for k, _ in grouped[suite]}
        require(len(cases) == CASES[suite] and counters[suite].total() == METRICS[suite],
                "incomplete inventory")
        for case in cases:
            labels = set(grouped[suite][case, widths[0]])
            require(labels and all(set(grouped[suite][case, n]) == labels for n in widths),
                    "inconsistent metrics across widths")
    return grouped, counters


def verdict(cell):
    out = [r["direction"] for r in cell.values()]
    if "loss" in out:
        return "Loss"
    if "open" in out:
        return "Open"
    if all(x == "inside" for x in out):
        return "Inside"
    if all(x == "gain" for x in out):
        return "Gain"
    return "Within"


def fmt(value):
    if not value or "inf" in value:
        return "—"
    val = float(value)
    if abs(val) < .05:
        return "≈0"
    return f"{val:+.1f}".replace("-", "−")


def render(rows):
    table, totals = cells(rows)
    print("# Every tested setting in the frozen performance gate\n")
    print("Read alongside the [method, limits and conclusions](PERFORMANCE.md). "
          "Changes are paired percentages of cost, with the original noise floors. "
          "Negative values favor Unslow. Each row uses only the matched launches for "
          "that case. A dash means there is no comparable metric.\n")
    print("**Loss** means at least one confirmed regression. **Open** means at least "
          "one unresolved comparison with no confirmed loss. **Gain** requires all "
          "bounds to clear the improvement thresholds. **Inside** requires all intervals "
          "to fit inside both limits. **Within** covers the other settings that meet all "
          "upper bounds. The last column includes every confirmed regression, including "
          "secondary latencies and fairness metrics absent from the change columns.\n")
    print("[All bounds, sample counts and individual decisions](results/gate.csv) · "
          "[Per-setting summary](results/cells.csv) · "
          "[Two focused probes outside this gate](results/focused.csv)\n")
    print("## Individual metrics\n")
    print("| Suite | Gain | Inside | Within | Open | Loss | Total |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for suite, counts in totals.items():
        values = " | ".join(str(counts[k]) for k in ("gain", "inside", "within", "open", "loss"))
        print(f"| {suite} | {values} | {counts.total()} |")
    for key, label in (("probes", "Scheduler probes"), ("criterion", "Criterion"),
                       ("http", "Fixed-rate HTTP")):
        print(f"\n## {label}\n")
        if key == "http":
            print("Case names include offered requests per second and persistent connections. "
                  "Wall time includes pacing. The same stock client drove both servers.\n")
        keys = {k: v for k, v in KEYS.items() if (k == "criterion_ns") == (key == "criterion")
                and not (key == "http" and k == "p999_ns")}
        print("| Case | Workers | Result | " + " | ".join(keys.values()) + " | Over limit |")
        print("| --- | ---: | --- |" + " ---: |" * len(keys) + " --- |")
        for (case, n), cell in sorted(table[key].items()):
            lost = [k.replace("_ns/op", "").replace("_ns", "").replace("_", " ")
                    for k, v in cell.items() if v["direction"] == "loss"]
            values = " | ".join(fmt(cell.get(k, {}).get("paired_change", "")) for k in keys)
            print(f"| {case} | {n} | {verdict(cell)} | {values} | {', '.join(lost) or '—'} |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    with parser.parse_args().path.open() as src:
        render(csv.DictReader(src))
