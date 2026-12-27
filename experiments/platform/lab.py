"""Paired releases using the public lab's plan and unmodified children."""
import argparse
import csv
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import random
from statistics import median
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "regression"))
import run as lab
from run import require

ARMS = ("base", "after")
REVS = dict(zip(ARMS, ("d5813d4e1e66a487f7137e9ae08d83028ce4e878",
                       "bf21eb79e9729d6decc4035cd8683afb93454c68")))
PLAN = dict(workers=[4], scale=.1, seed=261254, blocks=8, smoke=False, arms=[],
            select=["probe/lanes", "probe/chain", "probe/mutex", "probe/blocking", "remote/*"])


def schedule():
    # Keep the lab's exact seeded case/arm order within each copy. Alternate
    # which executable leads a group and reverse it in the next block.
    rng = random.Random(PLAN["seed"])
    flip = {(j["suite"], j["case"]): rng.randrange(2) for j in lab.plan(PLAN)}
    for j in lab.schedule(PLAN):
        reverse = flip[j["suite"], j["case"]] ^ (j["block"] % 2)
        yield j, list(reversed(ARMS) if reverse else ARMS)


def load(folder, arm):
    spec = spec_from_file_location(arm, folder / arm / "regression/run.py")
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in ("run.py", "checkout.py", "workloads.py"):
        require(mod.digest(mod.ROOT / name) == lab.digest(lab.ROOT / name), name)
    return mod


def compare_inputs(meta):
    require(len(meta["host"]["affinity"]) == 4, "CPU set")
    require(meta["plan"] == PLAN and meta["revisions"] == REVS, "plan or revisions")
    a, b = (meta["builds"][arm] for arm in ARMS)
    require(a["rustc"] == b["rustc"] and a["rustflags"] == b["rustflags"], "toolchain")
    require(a["binaries"]["matrix"] != b["binaries"]["matrix"], "identical clients")
    fixed = [{f: h for f, h in build["source"].items() if not f.startswith("src/")}
             for build in (a, b)]
    require(fixed[0] == fixed[1] and "regression/Cargo.lock" in fixed[0], "changed application")


def collect(dest, folder):
    require(sys.platform == "linux", "collect on Linux")
    mods = {arm: load(folder.resolve(), arm) for arm in ARMS}
    meta = dict(host=lab.host(), plan=PLAN, revisions=REVS,
                builds={arm: mod.fingerprint() for arm, mod in mods.items()})
    compare_inputs(meta)
    stamps = {arm: mod.stamps() for arm, mod in mods.items()}
    with dest.open("x") as out:
        print(json.dumps(meta, separators=(",", ":")), file=out, flush=True)
        for job, order in schedule():
            records = []
            for arm in order:
                mod = mods[arm]
                start = mod.cpu_snapshot()
                result = dict(job=job, started_ns=time.time_ns(),
                              rows=[mod.trial(job, engine) for engine in job["arms"]])
                result["machine_cpu"] = mod.cpu_interval(start, mod.cpu_snapshot())
                mod.validate(result, job)
                require(mod.stamps() == stamps[arm], "binary changed")
                records.append(result)
            print(json.dumps(dict(order=order, bundles=records), separators=(",", ":")),
                  file=out, flush=True)
    for arm, mod in mods.items():
        require(meta["builds"][arm] == mod.fingerprint(), "build changed")


def read(path):
    data = {}
    with path.open() as f:
        meta = json.loads(next(f))
        compare_inputs(meta)
        for raw, (job, order) in zip(f, schedule(), strict=True):
            entry = json.loads(raw)
            require(entry["order"] == order, "revision order")
            for arm, bundle in zip(order, entry["bundles"], strict=True):
                lab.validate(bundle, job)
                for r in bundle["rows"]:
                    k = r["suite"] + "/" + r["case"], r["arm"], arm
                    require(r["switches"] == r["voluntary"] + r["involuntary"], "switch total")
                    data.setdefault(k, []).append(r)
    require(len(data) == 54 and all(len(v) == 8 for v in data.values()), "incomplete grid")
    return data


def values(r):
    ns = r["primary"]
    costs = {"cpu_ns_job": 1000*(r["user_us"]+r["sys_us"])/r["ops"],
             "wall_ns": r["wall_ns"], "user_us": r["user_us"], "sys_us": r["sys_us"],
             "switches": r["switches"]}
    if ns:
        costs.update({k: ns[k] for k in ("p50_ns", "p99_ns", "p999_ns", "max_ns")})
    if r.get("lanes_ns"):
        costs["last_ns"] = max(r["lanes_ns"])
    return costs


def report(records):
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("case reference comparison metric initial final delta_pct min_pct max_pct lower".split())
    for case in sorted({k[0] for k in records}):
        comparisons = [((e, "base"), (e, "after")) for e in ("tokio", "unslow", "unslow4")]
        comparisons += [(("tokio", v), (e, v)) for v in ARMS for e in ("unslow", "unslow4")]
        for ref, new in comparisons:
            a, b = ([values(r) for r in records[(case, *key)]] for key in (ref, new))
            for k in a[0]:
                x, y = ([r[k] for r in rows] for rows in (a, b))
                pct = [100*(j/i-1) for i, j in zip(x, y) if i]
                changes = [round(f(pct), 3) for f in (median, min, max)] if len(pct) == 8 else [""]*3
                out.writerow([case, "-".join(ref), "-".join(new), k, median(x), median(y),
                              *changes, sum(i > j for i, j in zip(x, y))])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path)
    args = p.parse_args()
    if args.bin:
        collect(args.data, args.bin)
    report(read(args.data))
