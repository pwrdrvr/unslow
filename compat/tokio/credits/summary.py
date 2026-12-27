"""Rebuild the paired screen. Use effects.py for absolute costs and sensitivity."""
import argparse
import csv
from io import StringIO
from pathlib import Path
import sys

from effects import CASES, read, summarize, verify


HERE = Path(__file__).resolve().parent
METRICS = ("cpu", "wall", "p50", "p99", "p999", "maximum", "heavy_p99", "polls",
           "process_user", "process_sys", "process_switches")


def report(root):
    codes = {}
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["group", "case", "workers", "left", "right", "pairs",
                     *(f"{metric}_pct" for metric in METRICS), "lower_cpu", "lower_wall",
                     "lower_p50", "lower_p99", "lower_p999", "low_steal_pairs", "low_steal_cpu_pct"])
    processes = ops = steal = ticks = 0
    for group in CASES:
        trials = verify(read([root / (group + ".jsonl.gz")]), group, codes)
        for cell in trials.values():
            for runs in cell.values():
                for r in runs.values():
                    processes += 1
                    ops += r["ops"]
                    steal += r["steal_ticks"]
                    ticks += r["host_ticks"]
        cells = {}
        for row in summarize(trials, group):
            key = tuple(row[k] for k in ("case", "workers", "left", "right", "pairs"))
            cells.setdefault(key, {})[row["metric"]] = row
        for key, values in cells.items():
            def fmt(x):
                return "" if x == "" else format(x, ".3f")
            writer.writerow([group, *key,
                             *(fmt(values.get(m, {}).get("pct", "")) for m in METRICS),
                             *(values[m]["lower"] for m in METRICS[:5]),
                             values["cpu"]["low_steal_pairs"], fmt(values["cpu"]["low_steal_pct"])])
    return buffer.getvalue(), (processes, ops, len(codes), steal, ticks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=HERE / "raw")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    table, totals = report(args.raw)
    if args.check:
        if table.encode() != (HERE / "summary.csv").read_bytes():
            raise SystemExit("summary.csv differs")
    else:
        sys.stdout.write(table)
    print("%d processes, %d operations, %d binaries, %d steal in %d host ticks" % totals,
          file=sys.stderr)
