"""Test one yield after notifying a receiver, before a known 200 µs CPU section."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys

from compare import VARIANTS, plan, run_one
from report import read, require, SHA
from stage import HERE, REV, entries, sha, sources, stage

CASES = ("single", "double", "phase")
WIDTHS = (1, 4)
SEED = 261257
ROUNDS = 10000
PROBE = "benches/examples/scheduler_probe.rs"
BODIES = "benches/examples/scheduler_deadlines/probes.rs"
SOURCE_TREE = "c777482ae8c1233ac501f1f1262c7514e8d7c07ba2d08e92f4f884e9f9c7f83b"
CHANGED_TREE = "b3d3e01b3ecc68d6c811a9266b2e6e1f5f52bea4e86af78d65ee36c93968e5de"
EDITED = ("16852207c2058f095ced1153e61551a3369854bd68b89926c1e5da46403abc23",
          "8b5bfa1ab5e5d4c51999ed7b48ff4df56fa412511d36c0e2ae1b0c0f0b7e4cb1")


def runtime_digest(manifest):
    data = "".join(f"{v}  {p}\n" for p, v in sorted(manifest.items()) if p.startswith("src/"))
    return hashlib.sha256(data.encode()).hexdigest()


def cooperative(source):
    lines = source.splitlines(keepends=True)
    where = [i for i, line in enumerate(lines) if line.strip() == "burn(200);"]
    require(len(where) == 2, "expected the two CPU sections")
    for i in reversed(where):
        indent = lines[i].split("burn")[0]
        lines.insert(i, indent + "tokio::task::yield_now().await;\n")
    return "".join(lines)


def prepare(source, tree, runtime, cache):
    inputs = {str(p.relative_to(runtime)): sha(p) for p in (runtime / "src").rglob("*.rs")}
    require(runtime_digest(inputs) in (SOURCE_TREE, CHANGED_TREE), "unknown runtime source")
    stage(source, tree, runtime)
    root = tree / "source"
    probe = (root / PROBE).read_text()
    mod = "scheduler_deadlines/probes.rs"
    require(probe.count(mod) == 1, "changed module path")
    (root / PROBE).with_name("scheduler_reply.rs").write_text(
        probe.replace(mod, "scheduler_deadlines/cooperative.rs"))
    (root / BODIES).with_name("cooperative.rs").write_text(cooperative((root / BODIES).read_text()))
    env = dict(os.environ, CARGO_INCREMENTAL="0", RUSTFLAGS="--cfg tokio_unstable",
               CARGO_TARGET_DIR=str(cache.resolve()))
    env.pop("CARGO_ENCODED_RUSTFLAGS", None)
    for arm in ("stock", "owner"):
        with (tree / arm / "Cargo.toml").open("a") as f:
            f.write('\n[[example]]\nname="scheduler_reply"\n'
                    'path="../source/benches/examples/scheduler_reply.rs"\n')
        subprocess.run(["cargo", "build", "--release", "--locked", "-p", f"parity-{arm}",
                        "--example", "scheduler_probe", "--example", "scheduler_reply"],
                       check=True, cwd=tree, env=env, timeout=360)
        output = tree / "bin" / arm
        output.mkdir(parents=True)
        for mode, example in (("probe", "probe"), ("narrow", "reply")):
            shutil.copy2(cache / "release/examples" / f"scheduler_{example}", output / mode)
    digests = {str(p.relative_to(tree)): sha(p) for p in tree.glob("bin/*/*")}
    for path in (root / PROBE, root / BODIES, (root / PROBE).with_name("scheduler_reply.rs"),
                 (root / BODIES).with_name("cooperative.rs")):
        digests[str(path.relative_to(root))] = sha(path)
    digests["Cargo.lock"] = sha(tree / "Cargo.lock")
    digests.update(inputs)
    (tree / "replies.json").write_text(json.dumps(digests, sort_keys=True, indent=2)+"\n")


def jobs(blocks, start=0):
    require(blocks > 0 and blocks % 4 == 0 and start >= 0 and start % 4 == 0,
            "expected balanced groups of four")
    yield from plan("edits", WIDTHS, CASES, blocks, start, SEED)


def run(tree, output, blocks, start):
    require(sys.platform == "linux", "run on a dedicated Linux guest")
    require(not any(k.startswith("PROBE_") for k in os.environ), "remove probe overrides")
    list(sources(tree / "source"))
    sys.path.insert(0, str(tree / "source/benches/scheduler"))
    codes = json.loads((tree / "replies.json").read_text())
    bins = {(a, m): tree / "bin" / a / m for a, m in VARIANTS}
    digests = {k: sha(p) for k, p in bins.items()}
    require(len(set(digests.values())) == 4, "expected four binaries")
    require(all(codes[f"bin/{a}/{m}"] == digests[a, m] for a, m in bins), "binary changed")
    with output.open("x") as f:
        for job in jobs(blocks, start):
            row, = run_one("edits", bins, digests, job, 1, False)
            print(json.dumps(row, sort_keys=True, separators=(",", ":")), file=f, flush=True)
    print("Saved", len(list(jobs(blocks, start))), "matched launches")


def check_build(manifest, expected):
    require(runtime_digest(manifest) == expected, "wrong runtime")
    base = dict(entries())
    for p in (PROBE, BODIES):
        require(manifest[p] == base[p], "baseline source")
    require(manifest["Cargo.lock"] == sha(HERE / "Cargo.lock"), "dependency lock")
    changed = [str(Path(PROBE).with_name("scheduler_reply.rs")),
               str(Path(BODIES).with_name("cooperative.rs"))]
    require(tuple(manifest[p] for p in changed) == EDITED,
            "changed application sources")
    hashes = [manifest[f"bin/{arm}/{mode}"] for arm, mode in VARIANTS]
    require(len(set(hashes)) == 4 and all(map(SHA.fullmatch, hashes)), "binary identities")


def check_row(row, rep, n, case, variant, mode, pos, digest):
    require((row["rep"], row["n"], row["case"], row["variant"], row["flavor"], row["position"])
            == (rep, n, case, variant, mode, pos), "unexpected order or arm")
    require(row["source"] == REV and row["binary_sha256"] == digest,
            "source or program")
    require((row["rounds"], row["ops"], row["samples"], row["secondary"]) ==
            (ROUNDS, ROUNDS, ROUNDS, 0) and row["heavy_ns"] == [] and row["lanes"] == []
            and type(row["delayed"]) is int and 0 <= row["delayed"] <= ROUNDS, "work count")
    require(row["platform"] == "linux" and row["event_interval"] == 61 and not row["no_lifo"]
            and len(row["workers"]) == n and all(len(w) == 10 and min(w) >= 0
                                                  for w in row["workers"]), "runtime")
    require(0 <= row["steal_ticks"] <= row["host_ticks"] and
            all(0 <= row[k] < math.inf for k in ("sys", "user", "vol", "invol"))
            and all(0 < row[k] < math.inf for k in ("cpu_ns", "seconds", "wall")), "process")
    p50, p99, p999, worst = row["ns"]
    require(0 < p50 <= row["p95_ns"] <= p99 <= p999 <= worst < math.inf, "latency")
    # scheduler_probe sorts these same 10,000 samples and takes nearest ranks.
    # The >= 100 us count fixes which side of that cutoff each rank is on.
    ordinary = ROUNDS - row["delayed"]
    for rank, value in zip((5000, 9500, 9900, 9990, 10000),
                           (p50, row["p95_ns"], p99, p999, worst), strict=True):
        require((rank > ordinary) == (value >= 100_000), "late count vs percentile")


def validate(data, manifest, blocks):
    check_build(manifest, SOURCE_TREE)
    groups = defaultdict(list)
    for job, row in zip(jobs(blocks), data, strict=True):
        rep, n, case, arm, mode, pos = job
        variant = "base" if arm == "stock" else "candidate"
        check_row(row, rep, n, case, variant, mode, pos, manifest[f"bin/{arm}/{mode}"])
        groups[case, n, arm, mode].append(row)
    return groups


def measures(row):
    return dict(cpu_ns=row["cpu_ns"]/ROUNDS, wall_ns=row["seconds"]*1e9/ROUNDS,
                p50_ns=row["ns"][0], p99_ns=row["ns"][1], p999_ns=row["ns"][2],
                delayed_pct=100*row["delayed"]/ROUNDS, user_ms=row["user"]*1000,
                system_ms=row["sys"]*1000, switches=row["vol"] + row["invol"],
                polls=sum(w[0] for w in row["workers"]))


def summary(groups):
    for case in CASES:
        for n in WIDTHS:
            for arm in ("stock", "owner"):
                before, after = [[measures(r) for r in groups[case, n, arm, mode]]
                                 for mode in ("probe", "narrow")]
                for key in before[0]:
                    av = [r[key] for r in before]
                    bv = [r[key] for r in after]
                    pairs = list(zip(av, bv, strict=True))
                    pct = key == "delayed_pct"
                    changes = [b-a if pct else (b/a-1)*100 for a, b in pairs if pct or a]
                    valid = len(changes) == len(pairs)
                    yield dict(case=case, workers=n, arm=arm, metric=key, pairs=len(pairs),
                               original=round(median(av), 5), yielded=round(median(bv), 5),
                               lower=sum(b < a for a, b in pairs), unit="pp" if pct else "%",
                               paired=round(median(changes), 5) if valid else "",
                               low=round(min(changes), 5) if valid else "",
                               high=round(max(changes), 5) if valid else "")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    sub = args.add_subparsers(dest="action", required=True)
    build = sub.add_parser("build")
    for name in ("source", "tree", "runtime", "cache"):
        build.add_argument(name, type=Path)
    for name in ("run", "report"):
        p = sub.add_parser(name)
        p.add_argument("data", type=Path)
        p.add_argument("tree" if name == "run" else "manifest", type=Path)
        p.add_argument("--blocks", type=int, default=8)
        if name == "run":
            p.add_argument("--start", type=int, default=0)
    a = args.parse_args()
    if a.action == "build":
        prepare(a.source.resolve(), a.tree.resolve(), a.runtime.resolve(), a.cache.resolve())
    elif a.action == "run":
        run(a.tree.resolve(), a.data, a.blocks, a.start)
    else:
        groups = validate(read(a.data), json.loads(a.manifest.read_text()), a.blocks)
        rows = list(summary(groups))
        writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
