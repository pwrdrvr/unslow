"""Pick the fastest configuration on one order seed and score it on the other."""

import argparse
from collections import defaultdict
import gzip
from pathlib import Path
from statistics import median

import report
import run
import screen
from wide import placement, proxy_width, upstream, width


def studies(root):
    """Each trial enters exactly one pool of candidates, from a single binary set."""
    for name, module in (("width", width), ("placement", placement)):
        folder = root / "intel-followup"
        with gzip.open(folder / (name + ".jsonl.gz"), "rt") as f:
            rows = width.read(f, module.cases())
        for panel, route in placement.PANELS.items():
            if name == "placement":
                options = (("T", "S"), ("U", "H"))
            else:
                options = tuple(tuple(e + str(n) for n in width.WIDTHS[panel]) for e in "TU")
            yield (
                name,
                route,
                module.SEEDS,
                options,
                [r for r in rows if r["spec"]["panel"] == panel],
            )
    folder = root / "intel-proxy"
    rows = upstream.read(folder / "proxy-width.jsonl.gz", proxy_width.cases())
    options = tuple(tuple(e + str(n) for n in proxy_width.WIDTHS) for e in "TU")
    for key in ("shared", "per-client"):
        yield (
            "proxy-width",
            key,
            proxy_width.SEEDS,
            options,
            [r for r in rows if r["spec"]["policy"] == key],
        )


def score(name, case, seeds, options, rows):
    """Choose within each runtime. The scoring seed cannot change the choice."""
    index = defaultdict(dict)
    run.require(len(seeds) == len(set(seeds)) == 2, "two distinct seeds required")
    candidates = [label for group in options for label in group]
    run.require(
        len(options) == 2 and all(options) and len(candidates) == len(set(candidates)),
        "two disjoint lists of candidates required",
    )
    for r in rows:
        spec = r["spec"]
        label = spec["arm"] + str(spec.get("width", ""))
        key = spec["seed"], label
        run.require(key[0] in seeds and label in candidates, "extra configuration")
        block = spec["block"]
        run.require(block not in index[key], "duplicate in block")
        index[key][block] = r
    for seed in seeds:
        for label in candidates:
            run.require(set(index[seed, label]) == set(range(8)), "incomplete configuration")
    for train, test in (seeds, seeds[::-1]):

        def fastest(group):
            # Use schedule order for exact ties. No test-seed latency or cost input.
            return max(
                group,
                key=lambda label: median(
                    report.costs(r)["rate"] for r in index[train, label].values()
                ),
            )

        a, b = map(fastest, options)
        pairs = [(index[test, a][k], index[test, b][k]) for k in range(8)]
        values = [(report.costs(x), report.costs(y)) for x, y in pairs]
        ratios = screen.compare(values)
        record = dict(
            study=name,
            case=case,
            train=train,
            test=test,
            stock=a,
            unslow=b,
            stock_rps=round(median(x["rate"] for x, _ in values), 2),
            unslow_rps=round(median(y["rate"] for _, y in values), 2),
            verdict=screen.verdict(ratios),
            wins=sum(screen.verdict(screen.compare([pair])) == "win" for pair in values),
            lower_cpu=sum(y["total_cpu_ns"] < x["total_cpu_ns"] for x, y in values),
            faster=sum(y["rate"] > x["rate"] for x, y in values),
            clean_pairs=sum(
                proxy_width.persistent(x) and proxy_width.persistent(y) for x, y in pairs
            )
            if case == "per-client"
            else "",
        )
        for metric, ratio in zip(screen.FIELDS, ratios, strict=True):
            record[metric + "_medians_pct"] = round(100 * (ratio - 1), 4)
            record[metric + "_paired_pct"] = round(
                100 * median(y[metric] / x[metric] - 1 for x, y in values), 4
            )
        yield record


def save(root, check):
    records = [row for study in studies(root) for row in score(*study)]
    data = report.table(records).encode()
    path = root / "held-out.csv"
    if check:
        run.require(data == path.read_bytes(), "held-out comparison changed")
    else:
        with path.open("xb") as f:
            f.write(data)
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    for row in save(Path(__file__).parent / "results", parser.parse_args().check):
        print(
            row["study"],
            row["case"],
            row["test"],
            row["stock"],
            row["unslow"],
            row["verdict"],
            row["wins"],
            [row[k + "_medians_pct"] for k in screen.FIELDS],
        )
