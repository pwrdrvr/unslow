"""Keep the full-suite timeout, independent reproductions and altered observer separate."""
import argparse
from collections import Counter, defaultdict
from itertools import chain
from pathlib import Path
from statistics import median

from readiness import ARMS, CASES, HERE, N, SOURCE, plan
import report
from report import read, require

PREVIOUS = HERE.parents[2] / "experiments/rescue"


def full(rows):
    wanted = {k: v for k, v in report.expected().items() if k[1] == "test"}
    reference = report.tests(read(HERE.parent / "results/tests.jsonl.gz"), wanted)
    stock = [r["stock"] for r in reference.values()]
    prior = report.tests(chain(stock, read(PREVIOUS / "final-tests.jsonl.gz")), wanted)
    current = report.tests(chain(stock, rows), wanted)
    counts, exceptional = Counter(), []
    for key, pair in current.items():
        old = prior[key]["owner"]["cases"]
        actual = pair["owner"]["cases"]
        require(actual.keys() == old.keys(), "enabled names")
        exceptional.extend((key[-1], k, old[k], v) for k, v in actual.items() if old[k] != v)
        counts.update(actual.values())
    require(len(current) == 197 and counts == {"ok": 1542, "timeout": 3, "FAILED": 12},
            "changed result count")
    require(exceptional == [("rt_common", CASES[0], "ok", "timeout")], "changed outcomes")
    print("All targets", len(current), dict(counts), "differences", exceptional)
    key = "tests", "test", "rt_common"
    return {role: group[key]["owner"]["binary_sha256"]
            for role, group in (("published", prior), ("candidate", current))}


def observations(row):
    counts = Counter(row["outcomes"])
    require(counts.total() == N and set(counts) <= {"before", "already", "later", "censored"}
            and all(type(n) is int and n > 0 for n in counts.values()), "invalid outcomes")
    require(all(type(ns) is int and ns >= 0 and k != "before" for k, ns in row["waits"]),
            "invalid wait")
    require(Counter(k for k, ns in row["waits"]) == counts - Counter(before=counts["before"]),
            "delayed observations")
    return counts


def summary(rows, *, binaries=None, blocks=6):
    results = defaultdict(Counter)
    durations = defaultdict(list)
    seen = dict(binaries or {})
    for state, r in zip(plan(blocks), rows, strict=True):
        rep, pos, name, arm = state
        require((r["rep"], r["position"], r["name"], r["arm"]) == state, "test order")
        require(r["source"] == SOURCE and r["binary"] == seen.setdefault(arm, r["binary"]),
                "wrong input or linked binary")
        require(all(report.SHA.fullmatch(r[k]) for k in ("binary", "log"))
                and 0 < r["seconds"] < float("inf"), "invalid process record")
        if binaries is not None:
            require(r["status"] in (0, "timeout") and "outcomes" not in r, "unmodified run")
            if r["status"] == "timeout":
                require(r["seconds"] >= 30, "premature deadline")
            results[name, arm][r["status"]] += 1
        else:
            require(r["status"] == 0, "observation failed")
            results[name, arm].update(observations(r))
            durations[name, arm].extend(ns for k, ns in r["waits"] if k == "later")
    require(set(seen) == set(ARMS) and len(set(seen.values())) == len(ARMS), "client identity")
    for key in sorted(results):
        waits = durations[key]
        print(key[0].split("::")[-1], key[1], dict(results[key]),
              f"later observed after median {median(waits)/1000:.1f} µs" if waits else "")
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--after", type=Path, default=HERE / "after.jsonl.gz")
    args = p.parse_args()
    fingerprints = full(read(HERE / "tests.jsonl.gz"))
    require((PREVIOUS / "final-asm.csv").read_bytes() == (HERE / "assembly.csv").read_bytes(),
            "changed static counts")
    print("Original cases")
    summary(read(HERE / "exact.jsonl.gz"), binaries=fingerprints)
    print("Separate post-limit observer")
    summary(read(args.after))


if __name__ == "__main__":
    main()
