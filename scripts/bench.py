#!/usr/bin/env python3
"""Run the same release binary in fresh processes, rotating scheduler order."""
import argparse
import csv
import math
from pathlib import Path
import statistics
import subprocess
import sys

# Profile = case, logical jobs, clients, window, arithmetic rounds per job.
PROFILES = {
    "chain": ("chain", 262144, 32, 1, 16),
    "compute": ("chain", 65536, 32, 1, 1024),
    "fanout": ("fanout", 262144, 32, 16, 24),
    "yield": ("yield", 524288, 32, 1, 16),
    "skew": ("fanout", 65536, 1, 512, 1024),
    "inject": ("inject", 131072, 1, 128, 32),
    "echo": ("echo", 16384, 32, 1, 32),
}
ENGINES = ["tokio", "unslow1", "unslow4"]

# Separate fixed-work check in addition to the per-index oracle in compare.
CHECKSUMS = {
    "chain": 14800056920837877979, "compute": 10643188468226410664,
    "fanout": 11329707432125393952, "yield": 6095656275165708280,
    "skew": 10643188468226410664, "inject": 2767646828011896784,
    "echo": 13639409967433822518,
}


def host_ticks(path=Path("/proc/stat")):
    """Guest-wide CPU ticks. Exclude duplicate guest and guest_nice fields."""
    if sys.platform != "linux":
        return None
    try:
        with path.open() as f:
            values = f.readline().split()
        if len(values) >= 9 and values[0] == "cpu":
            return tuple(map(int, values[1:9]))
    except (ValueError, OSError):
        pass
    return None


def host_delta(start, end):
    if start and end:
        delta = [b - a for a, b in zip(start, end)]
        if min(delta) >= 0 and sum(delta):
            return {"host_ticks": sum(delta), "steal_ticks": delta[-1]}
    return {"host_ticks": "", "steal_ticks": ""}


def require(value, message):
    if not value:
        raise ValueError(message)


def validate_row(row, profile, cpu, engine, jobs, *, profiles=PROFILES, checksums=CHECKSUMS):
    case, fixed, clients, width, rounds = profiles[profile]
    workers = cpu * (4 if engine == "unslow4" else 1)
    expected = dict(engine=engine, case=case, budget=cpu, workers=workers,
                    owners=cpu, jobs=jobs, clients=clients, width=width, rounds=rounds)
    for key, value in expected.items():
        require(row[key] == str(value), f"wrong {key} for {profile} {engine} at {cpu}")
    if jobs == fixed:
        require(int(row["checksum"]) == checksums[profile], f"wrong {profile} checksum")
    wall = int(row["wall_ns"])
    user, system = int(row["user_us"]), int(row["sys_us"])
    require(wall > 0 and min(user, system) >= 0, "invalid process window")
    for name, value in (("cpu_ns_job", 1000 * (user + system) / jobs),
                        ("jobs_sec", 1e9 * jobs / wall),
                        ("cores", 1000 * (user + system) / wall)):
        require(math.isclose(float(row[name]), value, abs_tol=0.00051), f"invalid {name}")
    times = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "p999_ns", "max_ns")]
    require(0 <= min(times) and times == sorted(times), "invalid latency percentiles")
    if row.get("host_ticks") or row.get("steal_ticks"):
        total, steal = int(row["host_ticks"]), int(row["steal_ticks"])
        require(total > 0 and 0 <= steal <= total, "invalid guest CPU interval")
    if engine != "tokio":
        expected_spawns = {"chain": clients + 2 * jobs, "fanout": clients + jobs,
                           "yield": clients, "inject": jobs, "echo": 2 * clients}[case]
        require(int(row["spawns"]) == expected_spawns, "wrong task count")
        parts = [int(row[f"{kind}_moves"]) for kind in ("overload", "delay", "stall")]
        require(min(parts) >= 0 and sum(parts) == int(row["moves"]), "wrong move count")
        require(int(row["polls"]) >= max(expected_spawns, sum(parts)), "invalid poll count")


def validate_matrix(rows, *, repeat=None, cpus=None, profiles=None, scale=None):
    require(rows, "empty experiment")
    seen, positions, checksums, scales = set(), set(), {}, set()
    for r in rows:
        profile, engine = r["profile"], r["engine"]
        trial, position, cpu, jobs = map(int, (r["trial"], r["position"], r["budget"], r["jobs"]))
        require(profile in PROFILES and engine in ENGINES and min(trial, cpu, jobs) > 0,
                "bad trial or profile")
        validate_row(r, profile, cpu, engine, jobs)
        multiplier, extra = divmod(jobs, PROFILES[profile][1])
        scales.add(multiplier)
        require(not extra and len(scales) == 1, "unequal work scales")
        require(checksums.setdefault(profile, r["checksum"]) == r["checksum"], "unmatched result")
        key = profile, cpu, trial
        require((key, engine) not in seen and (key, position) not in positions, "duplicate trial")
        require(1 <= position <= len(ENGINES), "invalid run order")
        require(engine_order(trial - 1)[position - 1] == engine, "wrong scheduler order")
        seen.add((key, engine))
        positions.add((key, position))
    budgets = {int(r["budget"]) for r in rows}
    last = max(int(r["trial"]) for r in rows)
    require(len(seen) == len(checksums) * len(budgets) * last * len(ENGINES),
            "incomplete engine, budget or trial set")
    require(repeat is None or last == repeat, "unexpected trial count")
    require(cpus is None or set(cpus) == budgets, "unexpected budgets")
    require(profiles is None or set(profiles) == set(checksums), "unexpected profiles")
    require(scale is None or {scale} == scales, "unexpected job scale")


def engine_order(trial):
    # Three rotations followed by their reverses balance predecessor effects.
    offset = trial % len(ENGINES)
    order = ENGINES[offset:] + ENGINES[:offset]
    return order[::-1] if trial // len(ENGINES) % 2 else order


def summarize(rows, **plan):
    validate_matrix(rows, **plan)
    print("profile   cpu engine CPU ns/job Mjob/s  p99 us p999 us   csw   edges resumes  moves")
    for profile in dict.fromkeys(r["profile"] for r in rows):
        group = [r for r in rows if r["profile"] == profile]
        for cpu in sorted(set(r["budget"] for r in group), key=int):
            for engine in ENGINES:
                selected = [r for r in group if r["engine"] == engine and r["budget"] == cpu]
                if not selected:
                    continue

                def med(field):
                    return statistics.median(float(r[field]) for r in selected)

                moves = "-" if engine == "tokio" else f"{med('moves'):.0f}"
                print(f"{profile:9} {cpu:>3} {engine:7} {med('cpu_ns_job'):7.1f} "
                      f"{med('jobs_sec') / 1e6:8.3f} {med('p99_ns') / 1e3:7.2f} "
                      f"{med('p999_ns') / 1e3:7.2f} {med('switches'):5.0f} "
                      f"{med('cross_edges'):7.0f} {med('resume_changes'):7.0f} {moves:>6}")


def collect(args):
    rows, checksums = [], {}
    writer = None
    with args.out.open("w", newline="") as output:
        for trial in range(args.repeat):
            for profile in args.profiles:
                case, jobs, clients, width, rounds = PROFILES[profile]
                jobs *= args.scale
                for cpu in args.cpus:
                    for position, engine in enumerate(engine_order(trial)):
                        command = [args.binary, engine, case, cpu, jobs, clients, width, rounds]
                        start = host_ticks()
                        result = subprocess.run(list(map(str, command)), text=True,
                                                stdout=subprocess.PIPE, check=True, timeout=180)
                        counts = host_delta(start, host_ticks())
                        row, = csv.DictReader(result.stdout.splitlines())
                        row.update(counts)
                        validate_row(row, profile, cpu, engine, jobs)
                        if checksums.setdefault(profile, row["checksum"]) != row["checksum"]:
                            raise ValueError(f"unmatched checksum for {profile}, {cpu}, {engine}")
                        row = {"profile": profile, "trial": trial + 1, "position": position + 1, **row}
                        if not writer:
                            writer = csv.DictWriter(output, fieldnames=row.keys(), lineterminator="\n")
                            writer.writeheader()
                        writer.writerow(row)
                        output.flush()
                        rows.append(row)
            print(f"trial {trial + 1}/{args.repeat} complete", file=sys.stderr)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="target/release/examples/compare")
    parser.add_argument("--profiles", nargs="+", choices=PROFILES)
    parser.add_argument("--cpus", type=int, nargs="+", help="CPU budgets (default 1 4 8)")
    parser.add_argument("--repeat", type=int, help="trial count (default 6, all scheduler orders)")
    parser.add_argument("--scale", type=int, help="job multiplier (default 1)")
    parser.add_argument("--out", type=Path, default=Path("results.csv"))
    parser.add_argument("--summary", type=Path, help="summarize an existing CSV without running tests")
    args = parser.parse_args()
    if args.summary:
        with args.summary.open(newline="") as data:
            rows = list(csv.DictReader(data))
    else:
        args.repeat = 6 if args.repeat is None else args.repeat
        args.scale = 1 if args.scale is None else args.scale
        args.profiles = args.profiles or list(PROFILES)
        args.cpus = args.cpus or [1, 4, 8]
        if min([args.repeat, args.scale, *args.cpus]) < 1:
            parser.error("repeat, scale and cpus must be positive")
        if any(len(set(seq)) != len(seq) for seq in (args.cpus, args.profiles)):
            parser.error("budgets and profiles must be unique")
        rows = collect(args)
    summarize(rows, repeat=args.repeat, cpus=args.cpus, profiles=args.profiles, scale=args.scale)


if __name__ == "__main__":
    main()
