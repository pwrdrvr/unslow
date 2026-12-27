"""Replay a complete panel, check the work and report paired percentage changes."""

import argparse
from collections import defaultdict
import csv
import gzip
import io
import json
from pathlib import Path
from statistics import median
import sys

import run

HERE = Path(__file__).resolve().parent
BLOCKS = 8


def read_panel(folder, panel, blocks=BLOCKS):
    rows = []
    with gzip.open(folder / (panel + ".rows.gz"), "rt") as stream:
        for text, spec in zip(stream, run.plan(panel, blocks), strict=True):
            row = json.loads(text)
            run.require(row["smoke"] is False, "smoke data")
            run.validate(row, spec)
            found = row["binaries"]
            run.require(len(bytes.fromhex(found["application"])) == 32, "missing binary hash")
            if row["spec"]["client"] == "oha":
                run.require(found["oha"] == run.OHA_SHA, "oha hash")
            rows.append(row)
    run.require(len({r["binaries"]["application"] for r in rows}) == 1, "program changed")
    return rows


def costs(row):
    load, web, db = row["load"], row["web"], row["catalog"]
    jobs = load["jobs"]
    metrics = {"rate": 1e9 * jobs / load["elapsed_ns"]}
    for p in ("p50_ns", "p99_ns", "p999_ns", "max_ns"):
        if p in load:
            metrics[p.replace("_ns", "_us")] = load[p] / 1e3
    metrics["total_cpu_ns"] = 0
    for role, part in (("web", web), ("load", load["costs"]), ("catalog", db)):
        if part is None:
            continue
        u = part["user_us"] * 1000 / jobs
        s = part["sys_us"] * 1000 / jobs
        metrics[role + "_cpu_ns"] = u + s
        metrics[role + "_user_ns"] = u
        metrics[role + "_sys_ns"] = s
        metrics[role + "_switches"] = part["switches"] / jobs
        metrics["total_cpu_ns"] += u + s
    return metrics


def label(spec):
    def engine(value):
        return {
            "tokio": "T",
            "unslow": "U",
            "oha": "O",
            "tokio-ct": "T",
            "unslow-ct": "U",
            "tokio-sharded": "S",
            "unslow-sharded": "H",
        }[value]

    return engine(spec["server"]) + engine(spec["client"])


def comparisons(panel):
    # Server letter first, load generator second.
    if panel in ("oha", "paced"):
        return (("TO", "UO"),)
    if panel in run.PLACEMENT:

        def arm(name):
            if panel in run.EXTERNAL:
                return name + "O"
            return "T" + name if panel in run.CLIENT_LAYOUT else name + "T"

        return tuple((arm(a), arm(b)) for a, b in ("TU", "TS", "TH", "SH", "UH", "US"))
    return (("TT", "UT"), ("TT", "TU"), ("TT", "UU"), ("TU", "UU"), ("UT", "UU"))


def group(rows):
    settings = defaultdict(dict)
    for row in rows:
        s = row["spec"]
        key = s["panel"], s["case"], s["block"]
        name = label(s)
        run.require(name not in settings[key], "duplicate arm")
        settings[key][name] = row
    result = defaultdict(list)
    for (panel, case, block), matched in sorted(settings.items()):
        for before, after in comparisons(panel):
            result[panel, case, before, after].append((matched[before], matched[after]))
    return result


def paired(rows, blocks=BLOCKS, grouping=group, *, measure=costs):
    for (panel, case, before, after), pairs in grouping(rows).items():
        run.require(len(pairs) == blocks, "missing block")
        series = [(measure(a), measure(b)) for a, b in pairs]
        for metric in series[0][0]:
            left = [x[metric] for x, y in series]
            right = [y[metric] for x, y in series]
            gains = sum(
                b > a if metric in ("rate", "process_rate") else b < a
                for a, b in zip(left, right, strict=True)
            )
            changes = [100 * (b / a - 1) for a, b in zip(left, right, strict=True) if a > 0]

            def value(f):
                return round(f(changes), 4) if len(changes) == blocks else ""

            yield dict(
                panel=panel,
                case=case,
                before=before,
                after=after,
                metric=metric,
                pairs=blocks,
                first=round(median(left), 6),
                second=round(median(right), 6),
                better=gains,
                change_pct=value(median),
                min_pct=value(min),
                max_pct=value(max),
                zero_steal_pairs=sum(a["steal"] == b["steal"] == 0 for a, b in pairs),
            )


def table(records):
    records = list(records)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(records[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return output.getvalue()


def grid(data, show_all=False):
    print("Median of changes within block. Positive rate is faster. Sides are server then client.")
    print(
        "panel  case        change    webCPU clientCPU totalCPU    rate     p99   p99.9  n lower total / faster / lower p99"
    )
    summary = defaultdict(dict)
    for record in data:
        key = tuple(record[k] for k in ("panel", "case", "before", "after"))
        summary[key][record["metric"]] = record
    for (panel, case, before, after), fields in summary.items():
        if not show_all and before not in ("TO", "TT", "ST", "TS", "SO"):
            continue

        def cell(name):
            value = fields.get(name, {}).get("change_pct", "")
            return "       -" if value == "" else f"{value:+8.1f}"

        results = "".join(
            cell(name)
            for name in ("web_cpu_ns", "load_cpu_ns", "total_cpu_ns", "rate", "p99_us", "p999_us")
        )
        signs = "/".join(str(fields[name]["better"]) for name in ("total_cpu_ns", "rate", "p99_us"))
        print(f"{panel:6s} {case:11s} {before}>{after} {results}  {signs}")


def replay(folder, panels, blocks=BLOCKS):
    rows = []
    for panel in panels:
        data = read_panel(folder, panel, blocks)
        print(
            panel,
            len(data),
            "windows",
            sum(r["load"]["jobs"] for r in data),
            "verified responses,",
            sum(r["steal"] for r in data),
            "steal ticks of",
            sum(r["ticks"] for r in data),
            file=sys.stderr,
        )
        rows.extend(data)
    run.require(len({r["binaries"]["application"] for r in rows}) == 1, "program identity")
    return list(paired(rows, blocks))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path, default=HERE / "results", nargs="?")
    p.add_argument("--panels", choices=run.PANELS, nargs="+", default=run.PRIMARY)
    p.add_argument("--blocks", type=int, default=BLOCKS)
    p.add_argument("--csv", action="store_true")
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    data = replay(args.folder, args.panels, args.blocks)
    if args.check:
        run.require(
            table(data).encode() == (args.folder / "pairs.csv").read_bytes(),
            "paired report differs",
        )
    if args.csv:
        sys.stdout.write(table(data))
    else:
        grid(data)
