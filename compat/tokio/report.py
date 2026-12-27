"""Replay target coverage. This counts test outcomes and never measures performance."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

from audit import ARMS
from stage import entries

GROUPS = {
    ("tests", "test"): ("tokio/tests",),
    ("apps", "test"): ("tests-integration/tests",),
    ("apps", "bin"): ("tests-integration/src/bin",),
    ("apps", "example"): ("examples", "stress-test/examples"),
    ("scheduler", "example"): ("benches/examples",),
    ("scheduler", "bench"): ("benches",),
}
SHA = re.compile(r"[a-f0-9]{64}")
STARTED = {"ok", "FAILED", "timeout", "aborted"}
OUTCOMES = STARTED | {"ignored", "unrun"}
# Sorted test names from --list, plus every example argument list and
# Criterion function on the Linux reference build. No outcomes in these
# digests. A pairwise check alone misses a case disabled on both sides.
TEST_NAMES = "ce8680fbe7f099bf60ae2fedec0a3d19c7046402011323e50a4dfc038539ae40"
SMOKE_NAMES = "bdd9a38c24d7addd62c612d14964ec6dcfdfbd99a1437306dd36e6793bb1d892"


def require(value, msg):
    if not value:
        raise ValueError(msg)


def expected():
    result = {}
    for src, sha in entries():
        path = Path(src)
        if path.suffix != ".rs":
            continue
        for (group, kind), folders in GROUPS.items():
            if path.parent.as_posix() in folders:
                key = group, kind, path.stem
                require(key not in result, f"duplicate source {key}")
                result[key] = src, sha
    return result


def paired(rows, goals, key_fn):
    result = defaultdict(dict)
    for row in rows:
        arm, key = key_fn(row)
        require(arm in ARMS and key in goals and arm not in result[key],
                f"unknown or duplicate {arm} {key}")
        result[key][arm] = row
    require(goals.keys() == result.keys(), f"incomplete inventory {goals.keys() - result.keys()}")
    for key, arms in result.items():
        require(arms.keys() == set(ARMS), f"unpaired {key}")
    return result


def tests(rows, goals):
    def key(d):
        arm, kind = d["package"].split("-")
        return arm, (kind, "test", d["target"])

    groups = paired(rows, goals, key)
    for k, arms in groups.items():
        names = None
        for arm, d in arms.items():
            if d["status"] == "compile_error":
                require(d["errors"] and not d.get("cases"), "build failure accounting")
                continue
            require(SHA.fullmatch(d["binary_sha256"]), "test binary digest")
            cases = d["cases"]
            require(set(cases.values()) <= OUTCOMES, "unknown outcome")
            if names is not None:
                require(names == cases.keys(), f"different enabled tests {k}")
            names = cases.keys()
            if not names:
                require(d["status"] == "empty" and not d.get("attempts"), "empty file")
                continue
            attempts = d["attempts"]
            require(attempts and d["exit"] == attempts[0]["exit"]
                    and d["log_sha256"] == attempts[0]["log_sha256"], "first attempt")
            require(all(SHA.fullmatch(p["log_sha256"]) for p in attempts), "log digest")
            remaining = cases.keys()
            for prev, resume in zip(attempts, attempts[1:]):
                names_left = resume["exact"]
                require(prev["exit"] != 0 and 0 < len(names_left) == len(set(names_left))
                        and set(names_left) < remaining, "invalid test resumption")
                remaining = set(names_left)
            status = d["status"]
            require(status in {"passed", "failed", "ignored", "timeout"}, "process status")
            if status in {"passed", "ignored"}:
                require(len(attempts) == 1 and d["exit"] == 0 and
                        set(cases.values()) <= {"ok", "ignored"} and
                        ("ok" in cases.values()) == (status == "passed"), "invalid pass")
            else:
                require(d["exit"] != 0 and (status == "timeout") == (d["exit"] == "timeout"),
                        "unsuccessful process")
    return groups


def links(rows, goals):
    groups = paired(rows, goals, lambda d: (d["arm"], (d["group"], d["kind"], d["target"])))
    for key, arms in groups.items():
        for d in arms.values():
            require(goals[key] == (d["source"], d["source_sha256"]), f"source {key}")
            if d["status"] == "linked":
                require(SHA.fullmatch(d["binary_sha256"]), "linked binary digest")
            else:
                require(d["status"] == "compile_error" and d["errors"], "missing build failure")
    return groups


def runs(rows, programs):
    # One configuration is tried on each scheduler. Binaries which are
    # merely linked are outside this functional inventory.
    results = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        target = "scheduler", row["kind"], row["target"]
        arm, args = row["arm"], tuple(row["args"])
        require(target in programs and arm in ARMS and
                programs[target][arm]["status"] == "linked", "unlinked run")
        pair = results[target][args]
        require(arm not in pair and row["status"] in {"passed", "failed"}, "duplicate or bad run")
        require(SHA.fullmatch(row["output_sha256"]), "run digest")
        if row["status"] == "passed":
            require(row.get("exit", 0) == 0, "failed exit")
            if target[1] == "bench":
                require(args == ("--test",) and row["benchmarks"] and
                        len(set(row["benchmarks"])) == len(row["benchmarks"]), "criterion test")
            else:
                require(row["checked"] > 0, "unchecked work")
        pair[arm] = row
    require(set(results) == {k for k in programs if k[0] == "scheduler"}, "missing scheduler target")
    for key, settings in results.items():
        for pair in settings.values():
            require(set(pair) == set(ARMS), "unpaired smoke run")
            if all(r["status"] == "passed" for r in pair.values()):
                a, b = map(pair.get, ARMS)
                if key[1] == "bench":
                    require(sorted(a["benchmarks"]) == sorted(b["benchmarks"]), "benchmark names")
                elif key[2] != "scheduler_ticks":  # ticks intentionally skips missed slots
                    require(a["checked"] == b["checked"], f"different work {key}")
    return results


def applications(rows, programs):
    goals = {k: v for k, v in programs.items() if k[0] == "apps"}
    pairs = paired(rows, goals, lambda d: (d["arm"], ("apps", d["kind"], d["target"])))
    outcomes = {}
    for key, arms in pairs.items():
        for arm, d in arms.items():
            status = d["status"]
            if goals[key][arm]["status"] == "compile_error":
                require(status == "compile_error", "reported a run with no executable")
            elif key[2].startswith("named-pipe"):
                require(status == "windows_only", "platform stub")
            else:
                require(status in {"passed", "failed"}, "unexpected application status")
                outcomes.setdefault(key, {})[arm] = d
    return outcomes


def read(path):
    invoke = gzip.open if path.suffix == ".gz" else open
    with invoke(path, "rt", encoding="utf8") as stream:
        yield from map(json.loads, stream)


def locked(test, exercised):
    def fingerprint(items):
        canonical = json.dumps(sorted(items), separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    for arm in ARMS:
        require(fingerprint(
            [kind, name, sorted(pair[arm].get("cases", {}))]
            for (kind, _, name), pair in test.items()
            if pair[arm]["status"] != "compile_error"
        ) == TEST_NAMES, f"{arm} test inventory changed")
        require(fingerprint(
            [kind, name, list(args), sorted(pair[arm].get("benchmarks", []))]
            for (_, kind, name), jobs in exercised.items() for args, pair in jobs.items()
        ) == SMOKE_NAMES, f"{arm} scheduler inventory changed")


def summarize(cases, built, smoke, apps, *, frozen=False):
    goals = expected()
    test = tests(cases, {k: v for k, v in goals.items() if k[1] == "test"})
    bins = links(built, {k: v for k, v in goals.items() if k[1] != "test"})
    exercised = runs(smoke, bins)
    executed = applications(apps, bins)
    if frozen:
        locked(test, exercised)
    for (group, kind), _ in GROUPS.items():
        for arm in ARMS:
            selected = {k: v[arm] for k, v in (test | bins).items() if k[:2] == (group, kind)}
            counts = Counter()
            for k, row in selected.items():
                counts["compiled"] += row["status"] != "compile_error"
                counts["empty"] += row["status"] == "empty"
                series = [pair[arm] for pair in exercised.get(k, {}).values()]
                if arm in executed.get(k, {}):
                    series.append(executed[k][arm])
                counts["programs_run"] += bool(series or row.get("attempts"))
                if kind == "test":
                    counts.update(row.get("cases", {}).values())
                for s in series:
                    counts["runs"] += 1
                    counts["successful_runs"] += s["status"] == "passed"
                    counts["criterion_functions"] += len(s.get("benchmarks", []))
            yield {"group": group, "kind": kind, "arm": arm, "targets": len(selected),
                   "compiled": counts["compiled"], "empty": counts["empty"],
                   "programs_run": counts["programs_run"],
                   "cases_started": sum(counts[o] for o in STARTED),
                   **{o: counts[o] for o in sorted(OUTCOMES)},
                   "smoke_runs": counts["runs"], "successful_runs": counts["successful_runs"],
                   "criterion_functions": counts["criterion_functions"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cases", type=Path)
    p.add_argument("links", type=Path)
    p.add_argument("smoke", type=Path)
    p.add_argument("apps", type=Path)
    p.add_argument("--frozen", action="store_true", help="require the Linux reference inventory")
    args = p.parse_args()
    rows = list(summarize(read(args.cases), read(args.links), read(args.smoke), read(args.apps),
                          frozen=args.frozen))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
