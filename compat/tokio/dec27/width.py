"""Distinguish a pool's capacity from the width used by a workload."""
import csv
from statistics import median
import sys

import exposure as exp
from repeat import HERE, LAB, report, require, study


def placement(row):
    workers = row["workers"]
    require(len(workers) == row["n"] and all(len(w) == 10 for w in workers), "worker records")
    polls = [w[0] for w in workers]
    require(min(polls) >= 0, "invalid poll counts")
    # Some idle samples have no worker polls. Keep the empty value distinct.
    return sum(v > 0 for v in polls), sum(polls), max(polls) / sum(polls) if any(polls) else None


def describe(run, case, n, arm, rows):
    widths, counts, shares = zip(*map(placement, rows))
    nonempty = [x for x in shares if x is not None]
    clocks = [r["cpu_ns"] / 1e9 / r["seconds"] for r in rows]
    return dict(run=run, case=case, workers=n, program=arm, launches=len(rows),
                no_polls=widths.count(0), one_poller=widths.count(1), all_participated=widths.count(n),
                min_pollers=min(widths), max_pollers=max(widths), median_polls=median(counts),
                min_top_share=round(min(nonempty), 9) if nonempty else "",
                median_top_share=round(median(nonempty), 9) if nonempty else "",
                median_process_cores=round(median(clocks), 6),
                median_process_switches=median(r["vol"] + r["invol"] for r in rows))


def inspect(name, directory):
    codes = study.programs(report.read(directory / "links.jsonl.gz"))
    data = list(report.read(directory / "probes.jsonl.gz"))
    # Same paired-control checks as in exposure. Preserve the individual worker arrays.
    measured = list(exp.paired("probes", data, codes, *exp.PROFILES["probes"]))
    for (case, n), _ in measured:
        for variant, arm in (("base", "stock"), ("candidate", "unslow")):
            rows = [r for r in data if (r["case"], r["n"], r["variant"]) == (case, n, variant)]
            yield describe(name, case, n, arm, rows)


def render():
    data = list(inspect("original", LAB / "results")) + list(inspect("repeat", HERE / "results"))
    w = csv.DictWriter(sys.stdout, fieldnames=data[0].keys(), lineterminator="\n")
    w.writeheader()
    w.writerows(data)


if __name__ == "__main__":
    render()
