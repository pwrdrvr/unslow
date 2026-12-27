"""Replay both gates independently and identify results seen in both runs."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
import csv
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import accounting
import report
import study
import tables
from report import require


def load(path):
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def capture(func, *args):
    result = StringIO()
    with redirect_stdout(result):
        func(*args)
    return result.getvalue().encode()


def inventory(folder):
    """Check all linked scheduler programs, including programs outside the gate."""
    wanted = {k: v for k, v in report.expected().items() if k[0] == "scheduler"}
    links = report.links((r for r in report.read(folder / "links.jsonl.gz")
                          if r["group"] == "scheduler"), wanted)
    require(len(links) == 30 and all(r["status"] == "linked"
                                     for pairs in links.values() for r in pairs.values()), "links")
    return {(arm, kind, name): row["binary_sha256"]
            for (_, kind, name), pairs in links.items() for arm, row in pairs.items()}


def read_grid(folder):
    grid, _ = tables.cells(load(folder / "gate.csv"))
    return {(suite, name, n): metrics for suite, cells in grid.items()
            for (name, n), metrics in cells.items()}


def summary(cell):
    """Keep the CPU/wall question independent of p50, tails and secondary metrics."""
    joint = ("cpu_ns/op", "wall_ns/op")
    gain = None
    if all(key in cell for key in joint):
        gain = int(all(cell[key]["direction"] == "gain" for key in joint))
    return dict(result=tables.verdict(cell),
                cpu_wall=gain,
                losses=" ".join(sorted(k for k, row in cell.items() if row["direction"] == "loss")))


def compare(first, second):
    require(first.keys() == second.keys(), "setting inventory differs")
    for suite, name, n in sorted(first):
        a, b = (grid[suite, name, n] for grid in (first, second))
        require(a.keys() == b.keys(), f"metric inventory differs for {name}/{n}")
        for k in a:
            require(a[k]["pairs"] == b[k]["pairs"], "unequal repetitions")
            limits = [float(row[k]["budget"]) for row in (a, b) if row[k]["budget"]]
            require(len(set(limits)) <= 1, "different threshold")
        left, right = summary(a), summary(b)
        yield dict(suite=suite, case=name, workers=n,
                   original=left["result"], repeat=right["result"],
                   original_cpu_wall=left["cpu_wall"], repeat_cpu_wall=right["cpu_wall"],
                   original_losses=left["losses"], repeat_losses=right["losses"],
                   repeated_losses=" ".join(sorted(set(left["losses"].split()) &
                                                     set(right["losses"].split()))))


def show(settings):
    for suite in tables.WIDTHS:
        rows = [r for r in settings if r["suite"] == suite]
        print(suite, len(rows), "settings")
        print("  original", dict(Counter(r["original"] for r in rows)))
        print("  repeat", dict(Counter(r["repeat"] for r in rows)))
        for key in ("original", "repeat"):
            gains = [r for r in rows if r[key + "_cpu_wall"]]
            if gains:
                print(" ", key, "CPU and wall", len(gains), "with all limits met",
                      sum(r[key] not in ("Open", "Loss") for r in gains))
        flags = {
            "all gains": lambda r: r["original"] == r["repeat"] == "Gain",
            "all limits met": lambda r: {r["original"], r["repeat"]}.isdisjoint({"Open", "Loss"}),
            "CPU and wall gains": lambda r: r["original_cpu_wall"] and r["repeat_cpu_wall"],
            "at least one loss": lambda r: r["original"] == r["repeat"] == "Loss",
            "same metric regressed": lambda r: r["repeated_losses"],
        }
        print("  both", {label: len([r for r in rows if pred(r)]) for label, pred in flags.items()})


def derive(folder, source=None):
    records = inventory(folder)
    if source:
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "replay"
            study.run(source, folder, out, 6, 12, include_focus=True)
            for filename in ("cells.csv", "gate.csv", "focused.csv"):
                require((out / filename).read_bytes() == (folder / filename).read_bytes(),
                        f"{filename} does not match original decision code")
    require(capture(accounting.main, folder) == (folder / "accounting.csv").read_bytes(),
            "process accounting differs")
    require(capture(tables.render, load(folder / "gate.csv")) ==
            (folder.parent / "TABLES.md").read_bytes(), "table differs")
    return records, read_grid(folder)


def run(previous, current, source, output):
    old_binaries, first = derive(previous, source)
    new_binaries, second = derive(current, source)
    for arm in ("stock", "owner"):
        same = sum(old_binaries[k] == v for k, v in new_binaries.items() if k[0] == arm)
        print(arm, "byte-identical linked binaries", same, "of 30")
    settings = list(compare(first, second))
    show(settings)
    if output:
        study.write(output, settings)
    else:
        with TemporaryDirectory() as tmp:
            table = Path(tmp) / "comparison.csv"
            study.write(table, settings)
            require(table.read_bytes() == (current / table.name).read_bytes(), "comparison differs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
                        help="also check the ordered plan, hashes and original 763 decisions per run")
    parser.add_argument("--output", type=Path, help="write a new comparison instead of checking it")
    args = parser.parse_args()
    run(LAB / "results", HERE / "results", args.source.resolve() if args.source else None, args.output)
