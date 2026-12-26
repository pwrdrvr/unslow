"""Replay two rejected experiments in the size and timing of ordinary transfers."""
import argparse
from collections import defaultdict
import csv
import hashlib
from itertools import permutations
import json
import os
from pathlib import Path
from statistics import median
import subprocess

import boundaries
import run


STUDY = boundaries.study(True)
ARMS = {
    "ordinary": ("base", "floor32", "floor16"),
    "early": ("base", "early64", "early48"),
}
BASE = {
    "ordinary": "31bf6da17b008221f672c42167328ed2b2cadd21",
    "early": "5ac68ac41cb508f8886e7cc4dbc556df8305876f",
}
PROFILES = ("tiny128", "tiny256", "medium128", "medium129", "medium256",
            "medium257", "skew", "medium513", "medium768", "heavy128")


def ordinary(src, floor):
    # Preserve early wholesale transfers above the full-width threshold.
    data = src.replace("prev.width >= 2 * BLOCK", "prev.width >= limit")
    old = """                let blocks = (src.burst.remaining / BLOCK).min(MAX_HELPERS);
                for _ in 0..blocks {
                    if !self.offer_chunk(src, BLOCK) || src.depth() < 2 * BLOCK {"""
    new = """                let participants = (sample.width / FLOOR)
                    .min(self.config.owners)
                    .min(MAX_HELPERS + 1);
                let chunk = (sample.width / participants).min(BLOCK);
                let blocks = (src.burst.remaining / chunk).min(participants - 1);
                for _ in 0..blocks {
                    if !self.offer_chunk(src, chunk) {"""
    run.bench.require(data != src and data.count(old) == 1, "unexpected sample code")
    return data.replace(old, new.replace('FLOOR', str(floor)))


def early(src, size):
    # Allow earlier release after observing an ordinary group, still
    # retaining at least 32 tasks, when the current group is overloaded.
    marker = "        if depth >= 2 * BLOCK && (depth.is_multiple_of(32)"
    replacement = """        if depth == SIZE + 32 && q.burst.check_turn == turn
            && q.burst.producer == turn
            && let Some(prev) = q.burst.previous.as_ref()
            && prev.service == Service::Ordinary
            && (2 * BLOCK..self.group_limit()).contains(&prev.width)
            && prev.at.elapsed() <= HISTORY
        {
            let sent = if q.wide.poll == turn { q.wide.sent } else { 0 };
            if q.stats.nested_spawns.wrapping_sub(q.burst.before) == (depth + sent) as u64
                && self.offer_chunk(q, SIZE)
            {
                q.wide.observe(turn, depth, self.config.owners);
                q.wide.sent += SIZE;
                q.burst.check_turn = turn;
            }
        }
"""
    run.bench.require(src.count(marker) == 1, "unexpected producer code")
    return src.replace(marker, replacement.replace("SIZE", str(size)) + marker)


def variant(src, study, arm):
    if arm == "base":
        return src
    return {"ordinary": ordinary, "early": early}[study](src, int(arm[-2:]))


def plan(study):
    for trial, arms in enumerate(permutations(ARMS[study]), 1):
        for name in PROFILES:
            for budget, pool in ((4, "unslow1"), (8, "unslow1"), (8, "unslow4")):
                for pos, arm in enumerate(arms, 1):
                    yield dict(profile=name, budget=budget, pool=pool, trial=trial,
                               position=pos, arm=arm, engine=pool)


def collect(study, output):
    root = run.ROOT / "target" / "bursts" / output.stem
    info = output.with_suffix(".json")
    if output.exists() or info.exists() or root.exists():
        raise FileExistsError("choose a new output file and build directory")
    root.mkdir(parents=True)
    output.parent.mkdir(exist_ok=True, parents=True)
    manifest = {"base": BASE[study], "src": {}, "bins": {},
                "rustc": subprocess.check_output(["rustc", "-Vv"], text=True)}
    for arm in ARMS[study]:
        code = root / arm
        code.mkdir()
        archive = subprocess.check_output(["git", "archive", BASE[study], "Cargo.toml",
                                           "Cargo.lock", "src", "examples", "README.md"],
                                          cwd=run.ROOT)
        subprocess.run(["tar", "-x"], cwd=code, input=archive, check=True)
        burst = code / "src/scheduler/burst.rs"
        burst.write_text(variant(burst.read_text(), study, arm))
        manifest["src"][arm] = run.digest(burst)
        env = dict(os.environ, CARGO_TARGET_DIR=str(code / "target"))
        subprocess.run(["cargo", "build", "--release", "--locked", "--features", "tokio",
                        "--example", "compare"], cwd=code, env=env, check=True)
        manifest["bins"][arm] = run.digest(run.binary(root, arm, "compare"))
    info.write_text(json.dumps(manifest, indent=2) + "\n")
    with output.open("x") as stream:
        writer = None
        for item in plan(study):
            row = run.execute(root, item, STUDY)
            if writer is None:
                writer = csv.DictWriter(stream, fieldnames=row, lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            stream.flush()


def read(study, path):
    manifest = json.loads(path.with_suffix(".json").read_text())
    run.bench.require(manifest["base"] == BASE[study], "wrong comparison base")
    run.bench.require(set(manifest["bins"]) == set(ARMS[study]), "wrong binaries")
    rows = defaultdict(list)
    with path.open() as stream:
        for item, row in zip(plan(study), csv.DictReader(stream), strict=True):
            run.validate(row, item, STUDY)
            key = row["profile"], row["budget"], row["pool"]
            rows[key, row["arm"]].append(row)
    return rows


def verify_sources(study, path):
    manifest = json.loads(path.with_suffix(".json").read_text())
    src = subprocess.check_output(["git", "show", BASE[study] + ":src/scheduler/burst.rs"],
                                  text=True, cwd=run.ROOT)
    for arm in ARMS[study]:
        data = variant(src, study, arm).encode()
        run.bench.require(hashlib.sha256(data).hexdigest() == manifest["src"][arm],
                          "unexpected source for " + arm)


def report(study, path):
    rows = read(study, path)
    print("Order", " / ".join(ARMS[study]))
    print("Profile budget pool CPU(ns) Kjobs/s p99(us) p999(us) switches batches system_us")
    for key, arm in rows:
        if arm != "base":
            continue
        fields = []
        for field, divisor in (("cpu_ns_job", 1), ("jobs_sec", 1000), ("p99_ns", 1000),
                               ("p999_ns", 1000), ("switches", 1), ("batches", 1), ("sys_us", 1)):
            fields.append("/".join(str(round(median(float(row[field]) for row in rows[key, a])
                                             / divisor)) for a in ARMS[study]))
        print(*key, *fields)
    for name in ("host_ticks", "steal_ticks"):
        print(name, sum(int(row[name] or 0) for values in rows.values() for row in values))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=ARMS)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--summary", type=Path)
    parser.add_argument("--verify-sources", action="store_true",
                        help="requires the original Git commit")
    args = parser.parse_args()
    if args.out:
        collect(args.study, args.out)
    if args.verify_sources:
        verify_sources(args.study, args.out or args.summary)
    report(args.study, args.out or args.summary)
