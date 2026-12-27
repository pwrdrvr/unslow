"""Apply the existing CPU/rate/tail limits where both percentiles are available."""

import argparse
from pathlib import Path
from statistics import median

import report
import run

FIELDS = ("total_cpu_ns", "rate", "p99_us", "p999_us")


def verdict(s):
    # scripts/results.py thresholds. CPU includes both peers and any price RPC.
    cpu, rate, p99, p999 = s
    if cpu > 1.05 or rate < 0.95 or p99 > 1.05 or p999 > 1.10:
        return "loss"
    if cpu <= 0.95 and rate >= 1.05:
        return "win"
    return "other"


def compare(pairs):
    return [median(b[k] for _, b in pairs) / median(a[k] for a, _ in pairs) for k in FIELDS]


def evaluate(rows, blocks=report.BLOCKS, grouping=report.group, *, measure=report.costs):
    for (panel, case, before, after), pairs in grouping(rows).items():
        # The original external panels omitted p99.9. Fixed demand caps rate.
        if panel in run.EXTERNAL or panel == "client-paced":
            continue
        run.require(len(pairs) == blocks and blocks >= 2, "need at least two complete blocks")
        values = [(measure(a), measure(b)) for a, b in pairs]
        ratios = compare(values)
        outcomes = [verdict(compare([pair])) for pair in values]
        omitted = [verdict(compare(values[:i] + values[i + 1 :])) for i in range(blocks)]
        quiet = [
            m for (a, b), m in zip(pairs, values, strict=True) if a["steal"] == b["steal"] == 0
        ]
        yield dict(
            panel=panel,
            case=case,
            before=before,
            after=after,
            **{k + "_ratio": round(r, 6) for k, r in zip(FIELDS, ratios, strict=True)},
            verdict=verdict(ratios),
            pairs=blocks,
            wins=outcomes.count("win"),
            losses=outcomes.count("loss"),
            omitted_wins=omitted.count("win"),
            omitted_losses=omitted.count("loss"),
            quiet_pairs=len(quiet),
            quiet_verdict=verdict(compare(quiet)) if quiet else "",
        )


def verify(folder, panels, blocks, check):
    rows = [r for p in panels for r in report.read_panel(folder, p, blocks)]
    run.require(len({r["binaries"]["application"] for r in rows}) == 1, "executable differs")
    for name, data in (("pairs", report.paired(rows, blocks)), ("screen", evaluate(rows, blocks))):
        output = report.table(data)
        path = folder / (name + ".csv")
        if check:
            run.require(output.encode() == path.read_bytes(), f"{path} differs")
        else:
            with path.open("xb") as stream:
                stream.write(output.encode())
    print(folder, len(rows), "runs with", sum(r["load"]["jobs"] for r in rows), "requests")
    for row in evaluate(rows, blocks):
        if row["verdict"] == "win":
            print(
                row["panel"],
                row["case"],
                row["before"],
                row["after"],
                row["wins"],
                "of",
                blocks,
                "pairs and",
                row["omitted_wins"],
                "omissions",
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--check", action="store_true")
    p.add_argument("--panels", choices=run.PANELS, nargs="+", default=run.PRIMARY)
    p.add_argument("--blocks", type=int, default=report.BLOCKS)
    args = p.parse_args()
    verify(args.folder, args.panels, args.blocks, args.check)
