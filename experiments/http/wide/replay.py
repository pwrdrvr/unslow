"""Reproduce complete blocked comparisons on one machine. Never pool architectures."""

import argparse
import gzip
from collections import defaultdict
from pathlib import Path

import report
import run
import screen
from wide import plan, runner


def measures(r):
    if r["spec"]["stage"] != "jobs":
        return report.costs(r)
    m = r["measurement"]
    n = int(m["jobs"])
    d = {
        "total_cpu_ns": 1000 * (int(m["user_us"]) + int(m["sys_us"])) / n,
        "rate": 1e9 * n / int(m["wall_ns"]),
        "user_ns": int(m["user_us"]) * 1000 / n,
        "sys_ns": int(m["sys_us"]) * 1000 / n,
        "switches": int(m["switches"]) / n,
    }
    for k in ("p50", "p99", "p999", "max"):
        d[k + "_us"] = int(m[k + "_ns"]) / 1000
    return d


def contrasts(p):
    if p == "jobs32":
        return ("TU", "TR", "UR")
    if len(plan.arms(p)) == 2:
        return ("TU",)
    return ("TU", "TS", "TH", "SH", "UH")


def grouped(rows):
    trials = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        key = s["panel"], s["case"], s["block"]
        run.require(s["arm"] not in trials[key], "duplicate")
        trials[key][s["arm"]] = r
    groups = defaultdict(list)
    for (p, c, _), arms in sorted(trials.items()):
        run.require(arms.keys() == set(plan.arms(p)), "missing arm")
        for a, b in contrasts(p):
            groups[p, c, a, b].append((arms[a], arms[b]))
    return groups


def replay(root, stages=None):
    summary = []
    raw = []
    identity = {}
    machine = None
    total = 0
    launches = 0
    for seed in plan.SEEDS:
        for stage in stages or plan.PANELS:
            with gzip.open(root / f"{stage}-{seed}.jsonl.gz", "rt") as f:
                rows = runner.read(f, stage, seed)
            current = rows[0]["machine"]
            if machine is None:
                machine = current
            run.require(current == machine, "machine mismatch")
            for k, v in rows[0]["binaries"].items():
                if k == "peer":
                    k = "application"
                run.require(identity.setdefault(k, v) == v, "executable changed across panels")
            if stage != "jobs":
                total += sum(r["load"]["jobs"] for r in rows)
            launches += len(rows)
            args = dict(blocks=plan.blocks(stage), grouping=grouped, measure=measures)
            metrics = list(report.paired(rows, **args))
            raw.extend(dict(seed=seed, **m) for m in metrics)
            # At a fixed demand, a faster steady-state rate is not the objective.
            unrestricted = [r for r in rows if r["spec"]["panel"] != "pace32"]
            summary.extend(dict(seed=seed, **m) for m in screen.evaluate(unrestricted, **args))
    print(
        root.name,
        machine["arch"],
        len(machine["cores"]),
        "cores,",
        launches,
        "launches,",
        total,
        "HTTP responses",
    )
    return raw, summary


def persist(root, check=False, stages=None):
    metrics, results = replay(root, stages)
    for name, rows in (("pairs", metrics), ("screen", results)):
        path = root / (name + ".csv.gz")
        body = report.table(rows).encode()
        if check:
            run.require(gzip.decompress(path.read_bytes()) == body, f"{name} does not reproduce")
        else:
            with path.open("xb") as out:
                out.write(gzip.compress(body, mtime=0))
    twins = defaultdict(list)
    for r in results:
        twins[tuple(r[k] for k in ("panel", "case", "before", "after"))].append(r)
    wins = losses = 0
    for (p, c, a, b), repeats in twins.items():
        x, y = repeats
        if x["verdict"] == y["verdict"] == "win":
            wins += 1
            print(
                p,
                c,
                a,
                b,
                "pair wins",
                x["wins"],
                y["wins"],
                "omitted wins",
                x["omitted_wins"],
                y["omitted_wins"],
            )
        losses += int(x["verdict"] == y["verdict"] == "loss")
    print("Repeated wins", wins, "repeated losses", losses, "of", len(twins))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--check", action="store_true")
    p.add_argument("--stages", nargs="+", choices=plan.PANELS)
    args = p.parse_args()
    persist(args.folder, args.check, args.stages)
