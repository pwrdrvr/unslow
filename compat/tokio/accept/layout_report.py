"""Compare balanced choices for listener placement separately from the ordinary pool run."""
import argparse
import csv
from hashlib import sha256
import itertools
import json
from pathlib import Path
import sys

import layout
from replay import identity, pairs, read, validate
from run import HERE, MODES, require


def verify(rows, meta, runtime, limit):
    app = layout.source().encode() + (runtime / "examples/shared/usage.rs").read_bytes()
    digest = sha256(app).hexdigest()
    engine = identity(meta, digest)
    require(len(rows) == layout.COLS * layout.STEPS, "incomplete layout study")
    windows = {}
    for seq, (record, job) in enumerate(zip(rows, layout.schedule(), strict=True)):
        row = dict(record)
        rep, held, mode, position, arm, placement = job
        require(row.pop("layout", None) == placement, "wrong driver")
        validate(row, job[:-1], seq, layout.N, engine, digest, limit, layout.COLS)
        key = held, mode, f"{arm}-{placement}", rep
        require(key not in windows, "duplicate")
        windows[key] = row
    return windows


def changes(windows):
    for held, mode in itertools.product((0, 3), MODES):
        for left, right in itertools.combinations(layout.SETUPS, 2):
            a, b = ("-".join(k) for k in (left, right))
            if a.startswith("unslow") and b.startswith("tokio"):
                a, b = b, a
            first = sum(windows[held, mode, a, rep]["position"] <
                        windows[held, mode, b, rep]["position"] for rep in range(layout.STEPS))
            require(first * 2 == layout.STEPS, "pair order imbalance")
            for row in pairs(windows, layout.STEPS, held, (mode, a), (mode, b)):
                yield dict(mode=mode, left=a, right=b, **{
                    k: v for k, v in row.items() if k not in ("baseline", "variant")})


def report(windows):
    rows = list(changes(windows))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})
    values = list(windows.values())
    print(len(values), "launches,", sum(r["count"] for r in values), "connections,",
          sum(bool(r["steal"]) for r in values), "with steal,",
          sum(r["steal"] for r in values), "ticks of", sum(r["ticks"] for r in values),
          file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=HERE / "layouts")
    parser.add_argument("--runtime", type=Path, default=HERE.parents[2])
    args = parser.parse_args()
    data = args.data
    path = data / "windows.jsonl.gz"
    if path.exists():
        rows = read(path)
    else:
        rows = [r for i in range(layout.STEPS) for r in read(data / f"run-{i}.jsonl")]
    report(verify(rows, json.loads((data / "build.json").read_text()), args.runtime,
                  int((data / "tw_limit").read_text())))


if __name__ == "__main__":
    main()
