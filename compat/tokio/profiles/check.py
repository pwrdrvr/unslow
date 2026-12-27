"""Validate archived consumer identities, active features and compile expectations."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from exercise import CASES, check_features, require

HERE = Path(__file__).resolve().parent
ARMS = ("stock", "owner")


def clients(rows):
    counts = Counter()
    for row, (name, arm) in zip(rows, product(CASES, ARMS), strict=True):
        requested, body = CASES[name]
        require((row["case"], row["role"]) == (name, arm), "wrong case or dependency")
        require(row["requested"] == requested.split(), f"feature list for {name}")
        require(row["source"] == sha256(body.encode()).hexdigest(), f"body for {name}")
        actual = row["stock_features"]
        require(sorted(set(actual)) == actual, f"feature graph for {name}")
        check_features(name, arm, set(actual))
        expected = ("rejected_missing_multi" if name == "no_multi" else "tested"
                    if name in ("test", "paused") else "ran")
        require(row["result"] == expected, f"unexpected result for {name}/{arm}")
        counts[expected] += 1
    return counts


def snapshots(data, original):
    require(set(data) == set(ARMS) and data["stock"] == data["owner"], "macro outcomes differ")
    expected = {"rt": original["stock"]["narrow_checks"],
                "full": original["stock"]["macro_checks"]}
    require(data["stock"] == expected, "expected the pinned stock diagnostic outcomes")
    require(data["owner"]["rt"]["tests/fail/macros_core_no_default.rs"] == "ok",
            "expected missing multi-thread support to be diagnosed")
    return {name: dict(Counter(rows.values())) for name, rows in data["owner"].items()}


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("clients", type=Path, nargs="?", default=HERE / "clients.jsonl")
    p.add_argument("snapshots", type=Path, nargs="?", default=HERE / "snapshots.json")
    args = p.parse_args()
    with args.clients.open() as f:
        print("Client builds across both dependencies", dict(clients(map(json.loads, f))))
    archive = json.loads((HERE.parent / "results/fixtures.json").read_text())
    print("Pinned expectations per dependency", snapshots(json.loads(args.snapshots.read_text()), archive))


if __name__ == "__main__":
    main()
