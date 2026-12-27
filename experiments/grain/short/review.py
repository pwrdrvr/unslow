"""Collect, validate and compare short queues without pooling process tails."""
import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
from hashlib import sha256
import gzip
import io
from itertools import permutations, product
from pathlib import Path
import random
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
sys.path.insert(0, str(HERE.parent))
import study as grain

require = grain.bench.require
# Seeds and initial orders. A row for a fresh process is retained in every arm.
SERIES = {
    "estimate": (261324, ("base", "waited", "forecast")),
    "pairs": (261325, ("base", "aged", "twice")),
    "turns": (261326, ("base", "sampled", "recent")),
    "siblings": (261328, ("base", "siblings", "producer")),
    "position": (261329, ("tokio", "base", "forecast", "siblings", "producer")),
    "delay": (261330, ("base", "observed", "sustain")),
    "duration": (261331, ("tokio", "base", "producer", "observed", "sustain")),
    "repeat": (261332, ("base", "observed", "sustain", "twin")),
    "oldest": (261333, ("base", "slices", "spread")),
}
# Per-slot compute policy in prepare.py. Tuple order sets the selector argument.
SHAPES = {
    "hot": (4096, 14771030065467688011),
    "head": (4096, 11094487365915240822),
    "first-two": (4096, 7378749320000375523),
    "late-two": (4096, 12399516436465546111),
    "late-four": (4096, 4218130787236987370),
    "alternate-wave": (1024, 7112247145374429929),
    "step": (1024, 16157157406075754193),
    "all": (1024, 15385113454544721045),
    "light": (4096, 3843184646870007444),
    "medium": (65536, 10643188468226410664),
    "tiny": (65536, 926949699110574399),
    "alternate": (1024, 5789747373260613035),
}
EDGE = {
    "first-three": (2048, 2649968546279329240),
    "first-four": (2048, 3407949558880893424),
    "first-six": (1024, 2759630467663790683),
    "last-five": (1024, 5839097770417300641),
    "last-outlier": (2048, 126574917165633883),
    "step-down": (1024, 9479310370370375069),
    "fourth": (1024, 7578937613109438734),
    "alternating-rest": (1024, 5891641095906941167),
}
MEASURES = ("cpu_ns_job", "wall_ns", "p50_ns", "p99_ns", "p999_ns", "max_ns")


@dataclass(frozen=True)
class Run:
    block: int
    profile: str
    width: int
    owners: int
    engine: str
    position: int
    arm: str

    @property
    def key(self):
        return self.profile, self.width, self.owners, self.engine_multiplier

    @property
    def engine_multiplier(self):
        return 4 if self.engine == "unslow4" else 1

    @property
    def program(self):
        if self.width == 16:
            return "edge" if self.profile in EDGE else "shapes"
        return "mix8" if self.profile == "alternating" else "group8"

    @property
    def config(self):
        if self.width == 16:
            costs = EDGE if self.profile in EDGE else SHAPES
            jobs, checksum = costs[self.profile]
            return jobs, tuple(costs).index(self.profile) + 1, checksum, 0
        jobs, _, rounds, checksum = grain.PROFILES[self.profile]
        return jobs, rounds, checksum, 8

    def tags(self):
        return dict(block=self.block, profile=self.profile, engine_pos=self.position, pos=0,
                    grain=self.config[3], binary=self.program, arm=self.arm)

    def validate(self, row):
        jobs, rounds, checksum, size = self.config
        expected = dict(engine=self.engine, case="fanout", budget=self.owners, owners=self.owners,
                        workers=self.owners * self.engine_multiplier, jobs=jobs, clients=1,
                        width=self.width, rounds=rounds, checksum=checksum, **self.tags())
        for key, value in expected.items():
            require(str(row[key]) == str(value), f"bad {key} for {self}")
        grain.validate_process(row, jobs, self.width, size, self.engine)

    def launch(self, root):
        jobs, rounds, _, _ = self.config
        build = "base" if self.arm in ("twin", "tokio") else self.arm
        binary = root / build / "target/release/examples" / self.program
        cmd = ["taskset", "-c", f"0-{self.owners-1}", str(binary), self.engine, "fanout",
               str(self.owners), str(jobs), "1", str(self.width), str(rounds)]
        before = grain.bench.host_ticks()
        out = subprocess.check_output(cmd, timeout=50, text=True)
        delta = grain.bench.host_delta(before, grain.bench.host_ticks())
        row, = csv.DictReader(out.splitlines())
        row.update(delta, **self.tags())
        self.validate(row)
        return row


def cases(name):
    budgets = (4, 8)
    if name == "oldest":
        return (cases("delay") + tuple(product(EDGE, (16,), budgets, ("unslow1",)))
                + cases("duration"))
    if name in ("position", "duration"):
        return tuple(product(SHAPES, (16,), budgets, ("unslow1",)))
    if name == "repeat":
        return (tuple(product(("tiny", "skew"), (64, 120, 128, 129, 248, 256), budgets, ("unslow1",)))
                + tuple(product(("alternating", "costly"), (128, 129), budgets, ("unslow1",)))
                + tuple(product(EDGE, (16,), budgets, ("unslow1",))))
    widths = (64, 120, 128, 129, 248, 256)
    if name in ("siblings", "delay"):
        widths = (64, 120, 128, 129, 130, 132, 135, 136, 248, 256)
    return (tuple(product(("alternating", "costly"), widths, budgets, ("unslow1",)))
            + tuple(product(("skew", "tiny"), (64, 128, 248, 256), budgets, ("unslow1",)))
            + tuple(product(("alternating", "costly", "tiny", "skew"), (128,), budgets, ("unslow4",))))


def plan(name):
    seed, arms = SERIES[name]
    rng = random.Random(seed)
    settings = cases(name)
    blocks = {3: 6, 4: 12, 5: 10}[len(arms)]
    for block in range(blocks):
        deck = list(settings)
        rng.shuffle(deck)
        for case in deck:
            profile, width, budget, pool = case
            index = settings.index(case)
            if len(arms) == 3:
                order = tuple(permutations(arms))[(index + block) % 6]
            elif len(arms) == 5:
                order = [arms[(index + block // 2 + j) % 5] for j in (0, 1, 4, 2, 3)]
                if block % 2:
                    order.reverse()
            else:
                order = [arms[(index + block + j) % 4] for j in (0, 1, 3, 2)]
            for pos, arm in enumerate(order):
                engine = "tokio" if arm == "tokio" else pool
                yield Run(block, profile, width, budget, engine, pos, arm)


def archive(name):
    hashes = {}
    for line in (DATA / "raw.sha256").read_text().splitlines():
        digest, filename = line.split()
        require(filename not in hashes, "duplicate digest")
        hashes[filename] = digest
    payload = gzip.decompress((DATA / f"{name}.gz").read_bytes())
    require(sha256(payload).hexdigest() == hashes[name], f"bad digest {name}")
    return io.StringIO(payload.decode())


def read(name, file):
    groups = defaultdict(lambda: defaultdict(list))
    reader = csv.DictReader(file)
    require(len(set(reader.fieldnames)) == len(reader.fieldnames), "duplicate column")
    for run, row in zip(plan(name), reader, strict=True):
        require(None not in row and None not in row.values(), "malformed row")
        run.validate(row)
        groups[run.key][run.arm].append(row)
    return groups


def collect(name, root, path):
    with path.open("x") as f:
        writer = None
        for run in plan(name):
            row = run.launch(root)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
            f.flush()


def contrast(groups, reference, treatment, field):
    return [100 * (float(after[field]) / float(before[field]) - 1)
            for before, after in zip(groups[reference], groups[treatment], strict=True)]


def summary(name, data):
    for key, groups in sorted(data.items()):
        profile, width, owners, multiplier = key
        for arm in SERIES[name][1]:
            rows = groups[arm]
            record = dict(series=name, profile=profile, width=width, owners=owners, arm=arm,
                          engine=rows[0]["engine"], pool_factor=multiplier, blocks=len(rows))
            for field in MEASURES:
                record[field] = f"{median(float(r[field]) for r in rows):.3f}"
                changes = contrast(groups, "base", arm, field)
                record[field + "_pct"] = f"{median(changes):.2f}"
                if field in ("cpu_ns_job", "wall_ns", "p99_ns", "p999_ns"):
                    dropped = [median(changes[:i] + changes[i+1:]) for i in range(len(rows))]
                    record[field + "_omit_min"] = f"{min(dropped):.2f}"
                    record[field + "_omit_max"] = f"{max(dropped):.2f}"
                    record[field + "_lower"] = sum(x < 0 for x in changes)
            for field in ("user_us", "sys_us", "voluntary", "involuntary", "switches",
                          "moves", "batches", "overload_moves", "delay_moves", "stall_moves"):
                record[field] = median(int(r[field]) for r in rows) if rows[0][field] else ""
            for field in ("host_ticks", "steal_ticks"):
                record[field] = sum(int(r[field]) for r in rows)
            yield record


def render(records):
    out = io.StringIO()
    writer = None
    for item in records:
        if writer is None:
            writer = csv.DictWriter(out, fieldnames=list(item), lineterminator="\n")
            writer.writeheader()
        writer.writerow(item)
    return out.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", choices=SERIES)
    parser.add_argument("--input", type=Path, help="Replay a fresh CSV in place of its archive")
    parser.add_argument("--collect", type=Path, help="New output CSV to create")
    parser.add_argument("--builds", type=Path, help="Directory containing per-arm builds")
    parser.add_argument("--check", action="store_true", help="Compare all archived summaries")
    args = parser.parse_args()
    if args.check and any([args.series, args.input, args.collect]):
        parser.error("--check verifies the complete historical series only")
    if args.collect:
        if not args.series or not args.builds or args.input:
            parser.error("collect with --series and --builds")
        collect(args.series, args.builds, args.collect)
        args.input = args.collect
    if args.input and not args.series:
        parser.error("--input requires --series")
    names = [args.series] if args.series else SERIES
    result = []
    for name in names:
        with (args.input.open() if args.input else archive(name + ".csv")) as f:
            result.extend(summary(name, read(name, f)))
    report = render(result)
    if args.check:
        require(report == (HERE / "summary.csv").read_text(), "summary differs")
        print(f"Verified {sum(row['blocks'] for row in result)} launches in {len(names)} series")
    else:
        sys.stdout.write(report)


if __name__ == "__main__":
    main()
