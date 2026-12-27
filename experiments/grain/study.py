"""Collect or verify matched measurements of application task size and queue depth."""
import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
import gzip
from hashlib import sha256
import io
from itertools import permutations, product
import math
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

from build import SIZES

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
import bench

DIGESTS = {
    "groups": "c1f85e7a4de364d66525e960b6c43b0a9ee2c13682071a982c799735055aaa84",
    "depth": "d209d9647e0935aad3303d3ad3c25e5b0c5cbbee5d7c2d4d239a173ebe52d769",
}
# Jobs, original width, rounds and sum over the ordered per-index oracle.
PROFILES = {
    "medium128": (65536, 128, 1024, 10643188468226410664),
    "skew": (65536, 512, 1024, 10643188468226410664),
    "tiny": (65536, 512, 16, 926949699110574399),
    "costly": (4096, 128, 18000, 3843184646870007444),
    "alternating": (8192, 128, 18000, 17700300711722768840),
}
ENGINES = ("tokio", "unslow1", "unslow4")
LIMITS = {"tokio": "", "default": "32", "lower": "16"}
WIDTHS = (64, 120, 128, 129, 248, 256, 264, 512)
GRAINS = (0,) + SIZES  # 0 = original caller, 1 = grouped layout with one item.
MEASURES = ("cpu_ns_job", "wall_ns", "p50_ns", "p99_ns", "p999_ns", "max_ns")


def task_count(jobs, width, size):
    full, tail = divmod(jobs, width)
    group = max(1, size)
    return 1 + full * math.ceil(width / group) + math.ceil(tail / group)


def validate_process(row, jobs, width, grain, engine, *, host_ticks=True):
    """Check the common process window for the grain and short-group studies."""
    wall, user, kernel = (int(row[k]) for k in ("wall_ns", "user_us", "sys_us"))
    cpu = 1000 * (user + kernel)
    bench.require(wall > 0 and min(user, kernel) >= 0 and cpu > 0, "invalid clocks")
    for name, value in (("cpu_ns_job", cpu / jobs), ("jobs_sec", jobs * 1e9 / wall),
                        ("cores", cpu / wall)):
        bench.require(math.isclose(float(row[name]), value, abs_tol=.00051), name)
    tails = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "p999_ns", "max_ns")]
    bench.require(sorted(tails) == tails and 0 < tails[0] <= tails[-1] <= wall, "invalid tail")
    vol, inv = int(row["voluntary"]), int(row["involuntary"])
    bench.require(min(vol, inv) >= 0 and vol + inv == int(row["switches"]), "switch count")
    if host_ticks:
        ticks, stolen = int(row["host_ticks"]), int(row["steal_ticks"])
        bench.require(ticks > 0 and 0 <= stolen <= ticks, "host ticks")
    for key in ("cross_edges", "resume_changes"):
        bench.require(0 <= int(row[key]) <= jobs, key)
    fields = ("spawns", "polls", "moves", "overload_moves", "delay_moves", "stall_moves",
              "parks", "checks", "batches", "handoffs")
    if engine == "tokio":
        bench.require(not any(row[k] for k in fields), "unexpected control counters")
    else:
        spawns = task_count(jobs, width, grain)
        bench.require(min(int(row[k]) for k in fields) >= 0, "negative counter")
        bench.require(int(row["spawns"]) == spawns, "task count")
        moves = sum(int(row[k]) for k in fields if k.endswith("_moves"))
        bench.require(moves == int(row["moves"]), "move count")
        bench.require(int(row["polls"]) >= max(spawns, moves), "poll count")


@dataclass(frozen=True)
class Launch:
    block: int
    profile: str
    width: int
    budget: int
    engine_pos: int
    engine: str
    pos: int
    grain: int
    arm: str = ""

    @property
    def program(self):
        mixed = self.profile == "alternating"
        if not self.grain:
            return "alternate" if mixed else "compare"
        return ("mix" if mixed else "group") + str(self.grain)

    @property
    def key(self):
        return self.profile, self.width, self.budget, self.arm or self.engine, self.grain

    def tags(self):
        tags = dict(block=self.block, profile=self.profile, engine_pos=self.engine_pos,
                    pos=self.pos, grain=self.grain, binary=self.program)
        if self.arm:
            tags.update(arm=self.arm, configured=LIMITS[self.arm])
        return tags

    def validate(self, row):
        jobs, _, rounds, checksum = PROFILES[self.profile]
        workers = self.budget * (4 if self.engine == "unslow4" else 1)
        expected = dict(engine=self.engine, case="fanout", owners=self.budget, workers=workers,
                        budget=self.budget, jobs=jobs, clients=1, width=self.width,
                        rounds=rounds, checksum=checksum, **self.tags())
        for key, value in expected.items():
            bench.require(str(row[key]) == str(value), f"incorrect {key} at {self}")
        bench.require(("arm" in row) == bool(self.arm), "unexpected arm")
        validate_process(row, jobs, self.width, self.grain, self.engine)

    def run(self, binaries):
        jobs, _, rounds, _ = PROFILES[self.profile]
        args = ["taskset", "-c", f"0-{self.budget-1}", str(binaries / self.program),
                self.engine, "fanout", str(self.budget), str(jobs), "1", str(self.width), str(rounds)]
        env = os.environ.copy()
        if self.arm:
            env["UNSLOW_OVERLOAD"] = LIMITS[self.arm]
        before = bench.host_ticks()
        out = subprocess.check_output(args, timeout=40, env=env, text=True)
        delta = bench.host_delta(before, bench.host_ticks())
        row, = csv.DictReader(out.splitlines())
        row.update(delta, **self.tags())
        self.validate(row)
        return row


def plan(series):
    """Balance engine order and caller position separately across six blocks."""
    if series == "groups":
        rng = random.Random(261321)
        cases = tuple(product(PROFILES, (1, 4, 8)))
        orders = tuple(permutations(ENGINES))
        for block in range(6):
            shuffled = list(cases)
            rng.shuffle(shuffled)
            for profile, budget in shuffled:
                offset = block + cases.index((profile, budget))
                width = PROFILES[profile][1]
                for ep, engine in enumerate(orders[offset % 6]):
                    start = offset + 2 * ENGINES.index(engine)
                    for pos, delta in enumerate((0, 1, 5, 2, 4, 3)):
                        yield Launch(block, profile, width, budget, ep, engine, pos,
                                     GRAINS[(start + delta) % 6])
    elif series == "depth":
        rng = random.Random(261323)
        cases = tuple(product(("skew", "costly", "alternating", "tiny"), WIDTHS, (4, 8)))
        orders = tuple(permutations(LIMITS))
        for block in range(6):
            shuffled = list(cases)
            rng.shuffle(shuffled)
            for case in shuffled:
                for pos, arm in enumerate(orders[(block + cases.index(case)) % 6]):
                    engine = "tokio" if arm == "tokio" else "unslow1"
                    yield Launch(block, *case, pos, engine, 0, 8, arm)
    else:
        raise ValueError(series)


def load(series, path=None):
    if path:
        return path.read_bytes()
    data = gzip.decompress((HERE / "data" / f"{series}.csv.gz").read_bytes())
    bench.require(sha256(data).hexdigest() == DIGESTS[series], "raw digest")
    return data


def read(series, data):
    groups = defaultdict(list)
    for launch, row in zip(plan(series), csv.DictReader(io.StringIO(data.decode())), strict=True):
        launch.validate(row)
        groups[launch.key].append(row)
    return groups


def collect(series, path, binaries):
    with path.open("x") as output:
        writer = None
        for launch in plan(series):
            row = launch.run(binaries)
            if writer is None:
                writer = csv.DictWriter(output, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            output.flush()
    read(series, load(series, path))


def contrasts(series, groups):
    for key in sorted(groups):
        profile, width, budget, arm, grain = key
        if series == "groups":
            references = [(arm, 0), ("tokio", grain)]
            if grain > 1:
                references.append((arm, 1))
        else:
            references = [("tokio", 8), ("default", 8)]
        for ref_engine, ref_grain in references:
            ref = profile, width, budget, ref_engine, ref_grain
            if key == ref or (arm == "tokio" and series == "depth"):
                continue
            candidate, control = groups[key], groups[ref]
            bench.require(len(candidate) == len(control) == 6, "incomplete pairing")
            bench.require([int(r["block"]) for r in candidate] ==
                          [int(r["block"]) for r in control] == list(range(6)), "block order")
            row = dict(series=series, profile=profile, width=width, budget=budget, arm=arm,
                       grain=grain, reference=ref_engine, ref_grain=ref_grain)
            changes = {}
            for field in MEASURES:
                ratios = [float(a[field]) / float(b[field])
                          for a, b in zip(candidate, control, strict=True)]
                changes[field] = ratios
                row[field + "_pct"] = f"{100 * (median(ratios) - 1):.2f}"
            for fields, name in [(MEASURES[:2], "lower_cost_and_wall"),
                                 (("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns"), "lower_all")]:
                row[name] = sum(all(changes[k][i] < 1 for k in fields) for i in range(6))
            for side, values in (("test", candidate), ("ref", control)):
                for field in (*MEASURES, "jobs_sec", "cores", "user_us", "sys_us", "switches",
                              "spawns", "polls", "moves", "batches"):
                    v = [float(r[field]) for r in values if r[field] != ""]
                    row[f"{side}_{field}"] = f"{median(v):.4f}" if v else ""
                for field in ("host_ticks", "steal_ticks"):
                    row[f"{side}_{field}"] = sum(int(r[field]) for r in values)
            yield row


def summary(series, path=None):
    output = io.StringIO()
    writer = None
    for name in series:
        groups = read(name, load(name, path))
        for row in contrasts(name, groups):
            if writer is None:
                writer = csv.DictWriter(output, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    args = parser.add_mutually_exclusive_group()
    args.add_argument("--check", action="store_true")
    args.add_argument("--collect", choices=DIGESTS)
    args.add_argument("--replay", choices=DIGESTS)
    parser.add_argument("--bin", type=Path)
    parser.add_argument("--out", type=Path, help="fresh raw CSV for --collect")
    parser.add_argument("--input", type=Path, help="raw CSV for --replay")
    opts = parser.parse_args()
    if opts.collect:
        if not opts.bin or not opts.out:
            parser.error("--collect requires --bin and --out")
        collect(opts.collect, opts.out, opts.bin)
    elif opts.replay:
        if not opts.input:
            parser.error("--replay requires --input")
        sys.stdout.write(summary((opts.replay,), opts.input))
    elif opts.check:
        data = summary(DIGESTS)
        bench.require(data.encode() == (HERE / "summary.csv").read_bytes(), "report mismatch")
        print(f"Verified 2,772 processes and {len(data.splitlines()) - 1} paired contrasts.")
    else:
        sys.stdout.write(summary(DIGESTS))


if __name__ == "__main__":
    main()
