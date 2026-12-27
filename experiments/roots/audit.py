"""Cross-check the archived workloads, link identities and compatibility runs."""
import csv
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
from statistics import median


HERE = Path(__file__).resolve().parent


def require(value, reason):
    if not value:
        raise ValueError(reason)


def outcomes(path):
    with gzip.open(path, "rt") as data:
        files = {}
        for row in map(json.loads, data):
            key = row["package"], row["target"]
            require(key not in files and len(bytes.fromhex(row["binary_sha256"])) == 32, "test")
            files[key] = row["cases"]
    require(len(files) == 197, "test inventory")
    require(sum(map(len, files.values())) == 1557, "test count")
    return files


def parity():
    base = outcomes(HERE.parent / "coordinator/combined.jsonl.gz")
    tested = outcomes(HERE / "combined.jsonl.gz")
    require(base == tested, "test case names or outcomes changed")
    print("Compatibility", Counter(v for group in tested.values() for v in group.values()))


def assembly(name):
    result = {}
    with (HERE / (name + "-asm.csv")).open() as f:
        for row in csv.DictReader(f):
            symbol = row.pop("symbol").replace("root_compare::", "compare::")
            require(symbol not in result, "duplicate symbol")
            result[symbol] = row
    return result


def binaries():
    names = {}
    for line in (HERE / "binaries.sha256").read_text().splitlines():
        digest, name = line.split()
        require(len(bytes.fromhex(digest)) == 32 and name not in names, "executable hash")
        names[name] = digest
    require(set(names) == {"reference", "unmodified", "root_compare", "root_wait"}
            and len(set(names.values())) == 4, "distinct executables")
    for item in map(json.loads, (HERE / "waves/log.jsonl").read_text().splitlines()):
        require(item["binary"] == names["root_wait"], "wave client")
    for file in ("roots", "costs"):
        with gzip.open(HERE / f"{file}.csv.gz", "rt") as f:
            for row in csv.DictReader(f):
                name = "reference" if row["arm"] in {"reference", "stock"} else "root_compare"
                require(row["binary"] == names[name], "changed binary across studies")
    with gzip.open(HERE / "defaults.csv.gz", "rt") as fh:
        from defaults import validate
        for name, digest in validate(list(csv.DictReader(fh))).items():
            require(names[name] == digest, "default controls")
    new = assembly("root_compare")
    require(new == assembly("reference") == assembly("unmodified") and len(new) == 30, "static sites differ")
    print("Identical counts in", len(new), "matched bodies",
          {field: sum(int(r[field]) for r in new.values())
           for field in ("instructions", "lock", "mem_xchg")})


def change(before, after):
    deltas = [100 * (b/a - 1) for a, b in zip(before, after, strict=True)]
    require(len(deltas) == 8, "incomplete socket pairs")
    return dict(lower=sum(x < 0 for x in deltas), higher=sum(x > 0 for x in deltas),
                paired_pct=round(median(deltas), 4), min_pct=round(min(deltas), 4),
                max_pct=round(max(deltas), 4))


def details():
    # Process CPU is only available for both origins combined.
    groups = defaultdict(lambda: defaultdict(dict))
    for name in ("processes", "peaks"):
        with (HERE / f"waves/{name}.csv").open() as f:
            for row in csv.DictReader(f):
                if name == "peaks":
                    row["cpu"] = float(row["user"]) + float(row["sys"])
                    group = ("combined", "all")
                else:
                    group = (row["origin"], row["shape"])
                block = groups[group][int(row["block"])]
                require(row["arm"] not in block, "duplicate observation")
                block[row["arm"]] = row
    for (origin, shape), blocks in sorted(groups.items()):
        fields = (("cpu", "user", "sys", "vol", "invol") if origin == "combined" else
                  ("submission_p50_ns", "write_p50_ns", "reader_p50_ns", "reader_p99_ns",
                   "wake_poll_p50_ns", "complete_p50_ns", "complete_p99_ns",
                   "due_complete_p50_ns", "due_complete_p99_ns"))
        for left, right in (("base", "spread"), ("threshold", "both"), ("base", "both")):
            for field in fields:
                def values(arm):
                    return [float(b[arm][field]) for b in blocks.values()]
                before, after = values(left), values(right)
                yield dict(origin=origin, shape=shape, reference=left, arm=right, metric=field,
                           before=round(median(before), 6), after=round(median(after), 6),
                           **change(before, after))


if __name__ == "__main__":
    import argparse
    from compare_roots import table

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="update the breakdown")
    args = parser.parse_args()
    path = HERE / "waves/breakdown.csv"
    rows = table(list(details()))
    if args.write:
        path.write_bytes(rows)
    require(path.read_bytes() == rows, "socket breakdown changed")
    from compare_roots import summarize
    with gzip.open(HERE / "costs.csv.gz", "rt") as fh:
        rows = table(list(summarize(csv.DictReader(fh),
                                    (("stock", "spread"), ("stock", "threshold")))))
    path = HERE / "stock_pairs.csv"
    if args.write:
        path.write_bytes(rows)
    require(path.read_bytes() == rows, "stock comparisons changed")
    binaries()
    parity()
