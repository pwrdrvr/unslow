"""A separate setup-only comparison. Hold the HTTP client fixed."""
import argparse
import csv
from collections import defaultdict
from hashlib import sha256
from math import isfinite
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
from statistics import median

from audit import ARMS, sha
from compare import plan, run_one
from report import read, require, SHA
from stage import HERE, REV, entries, stage, sources

APPS = {"probes": "scheduler_probe", "http": "scheduler_service"}
# Fixed full rounds, one worker. The blocking API is intentionally out of scope.
PROBES = ("uds", "tcp", "timer", "ping", "chain", "lanes", "inject", "yield")
# compare.plan's Williams order interleaves original and changed programs.
MODES = {"probe": "pool", "narrow": "shared"}
HELPER = "one_driver.rs"


def revise(text):
    origin = "tokio::runtime::Builder::new_multi_thread()"
    marker = ".build()\n            .unwrap();"
    require(text.count(origin) == text.count(marker) == 1, "unexpected setup")
    result = text.replace(origin, "tokio::runtime::Builder::new_current_thread()")
    return result.replace(marker, marker + "\n        let rt = crate::one_driver::Driver::start(rt);") + (
        '\n#[path = "one_driver.rs"]\nmod one_driver;\n')


def build(source, tree, runtime, target):
    stage(source, tree, runtime)
    folder = tree / "source/benches/examples"
    shutil.copyfile(HERE / HELPER, folder / HELPER)
    digests = {HELPER: sha(folder / HELPER)}
    for name in APPS.values():
        original = folder / f"{name}.rs"
        revised = folder / f"{name}_shared.rs"
        revised.write_text(revise(original.read_text()))
        digests[original.name] = sha(original)
        digests[revised.name] = sha(revised)
        for arm in ARMS:
            with (tree / arm / "Cargo.toml").open("a") as manifest:
                manifest.write(f'\n[[example]]\nname = "{name}_shared"\n'
                               f'path = "../source/benches/examples/{revised.name}"\n')
    env = dict(os.environ, CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(target),
               RUSTFLAGS="--cfg tokio_unstable")
    for arm in ARMS:
        args = ["--locked", "--release", "-p", "parity-" + arm]
        examples = [app + suffix for app in APPS.values() for suffix in ("", "_shared")]
        for cmd in ("test", "build"):
            names = [e for e in examples if cmd == "build" or e.endswith("_shared")]
            flags = [a for name in names for a in ("--example", name)]
            subprocess.run(["cargo", cmd, *args, *flags], cwd=tree, env=env,
                           check=True, timeout=300)
        for name in examples:
            binary = f"bin/{arm}/{name}"
            (tree / binary).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target / "release/examples" / name, tree / binary)
            digests[binary] = sha(tree / binary)
    (tree / "programs.json").write_text(json.dumps(digests, sort_keys=True, indent=2) + "\n")


def paths(manifest, suite):
    name = APPS[suite]
    pin = dict(entries())[f"benches/examples/{name}.rs"]
    require(manifest[f"{name}.rs"] == pin and manifest[HELPER] == sha(HERE / HELPER), "source hash")
    files = {(arm, code): f"bin/{arm}/" + name + ("_shared" if code == "narrow" else "")
             for arm in ARMS for code in MODES}
    keys = {manifest[file] for file in files.values()}
    require(len(keys) == 4 and all(SHA.fullmatch(k) for k in keys), "distinct binaries")
    return files


def check_source(source, manifest):
    for name in APPS.values():
        original = source / "benches/examples" / f"{name}.rs"
        target = sha256(revise(original.read_text()).encode()).hexdigest()
        require(manifest[f"{name}_shared.rs"] == target, "modified setup")


def jobs(suite, start, count):
    import service
    cases = PROBES if suite == "probes" else service.CASES
    yield from plan("edits", [1], cases, count, start, 261227)


def collect(tree, suite, path, start, count):
    if sys.platform != "linux" or start < 0 or count <= 0:
        raise ValueError("use Linux and positive counts")
    require(not any(k.startswith("PROBE_") for k in os.environ), "remove probe overrides")
    folder = tree / "source/benches/examples"
    manifest = json.loads((tree / "programs.json").read_text())
    for item, digest in manifest.items():
        require(sha((tree if "/" in item else folder) / item) == digest, "inputs " + item)
    files = paths(manifest, suite)
    binaries = {key: tree / file for key, file in files.items()}
    hashes = {key: manifest[file] for key, file in files.items()}
    with path.open("x") as output:
        for job in jobs(suite, start, count):
            row, = run_one(suite, binaries, hashes, job, 1, False)
            row["flavor"] = MODES[job[4]]
            print(json.dumps(row, sort_keys=True, separators=(",", ":")), file=output, flush=True)


def verify(manifest, suite, rows, count):
    import matrix, gate, service
    require(count > 0 and count % 4 == 0, "complete order cycles")
    bins = paths(manifest, suite)
    groups = defaultdict(dict)
    for job, d in zip(jobs(suite, 0, count), rows, strict=True):
        rep, n, case, arm, code, pos = job
        engine = "base" if arm == "stock" else "candidate"
        require((d["rep"], d["position"], d["variant"], d["flavor"]) ==
                (rep, pos, engine, MODES[code]), "order")
        require((d["binary_sha256"], d["source"]) == (manifest[bins[arm, code]], REV),
                "binary or source")
        require(d["platform"] == "linux" and 0 <= d["steal_ticks"] <= d["host_ticks"], "host")
        require(all(isfinite(d[k]) and d[k] >= 0 for k in ("user", "sys", "vol", "invol")),
                "process accounting")
        if suite == "http":
            require(d["client_sha256"] == manifest[bins["stock", "probe"]], "changed client")
            require(not d["smoke"] and d["workers"] == n and
                    (d["case"], d["rate"], d["lanes"]) == case, "server setup")
            metrics = service.costs(d)
            metrics["p999_ns"] = d["p999"]
            metrics["start_late_p99_ns"] = d["start_late_p99_ns"]
            metrics["driver_cpu_ns/op"] = d["driver_cpu_ns"] / d["count"]
            metrics["combined_cpu_ns/op"] = (d["cpu_ns"] + d["driver_cpu_ns"]) / d["count"]
            metrics["user_ns/op"] = d["usage"][0] * 1000 / d["count"]
            metrics["system_ns/op"] = d["usage"][1] * 1000 / d["count"]
            metrics["switches"] = sum(d["usage"][2:])
            label = "/".join(map(str, case))
        else:
            require((d["n"], d["case"], d["rounds"]) == (n, case, matrix.ROUNDS[case]),
                    "wrong workload")
            require(not d["no_lifo"] and d["event_interval"] == 61, "override")
            metrics = {k: v[0] for k, v in gate.metrics(d).items()}
            metrics["process_user_ms"] = 1000 * d["user"]
            metrics["process_system_ms"] = 1000 * d["sys"]
            metrics["switches"] = d["vol"] + d["invol"]
            label = case
        groups[label, arm, MODES[code]][rep] = metrics
    return groups


def report(groups, count):
    for label in sorted({key[0] for key in groups}):
        for old, new in ((("stock", "pool"), ("stock", "shared")),
                         (("owner", "pool"), ("owner", "shared")),
                         (("stock", "shared"), ("owner", "shared")),
                         (("stock", "pool"), ("owner", "shared"))):
            before = groups[label, *old]
            after = groups[label, *new]
            for metric in before[0]:
                a = [before[r][metric] for r in range(count)]
                b = [after[r][metric] for r in range(count)]
                delta = [100*(y/x-1) for x, y in zip(a, b) if x]
                changes = [round(f(delta), 4) for f in (median, min, max)] if len(delta)==count else [""]*3
                yield [label, "-".join(old), "-".join(new), metric, count,
                       round(median(a), 4), round(median(b), 4), *changes,
                       sum(y < x for x, y in zip(a, b))]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("build", "collect", "report"))
    p.add_argument("source", type=Path)
    p.add_argument("tree", type=Path)
    p.add_argument("--runtime", type=Path, default=HERE.parents[1])
    p.add_argument("--cache", type=Path)
    p.add_argument("--suite", choices=APPS)
    p.add_argument("--data", type=Path)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--blocks", type=int, default=8)
    args = p.parse_args()
    source, tree = args.source.resolve(), args.tree.resolve()
    if args.action == "build":
        build(source, tree, args.runtime.resolve(), (args.cache or tree/"target").resolve())
    else:
        if not (args.suite and args.data):
            p.error("specify --suite and --data")
        list(sources(source))
        sys.path.insert(0, str(source / "benches/scheduler"))
        manifests = json.loads((tree / "programs.json").read_text())
        check_source(source, manifests)
        if args.action == "collect":
            collect(tree, args.suite, args.data, args.start, args.blocks)
        else:
            checked = verify(manifests, args.suite, read(args.data), args.blocks)
            w = csv.writer(sys.stdout, lineterminator="\n")
            w.writerow("case before after metric pairs old new change_pct min_pct max_pct lower".split())
            w.writerows(report(checked, args.blocks))
