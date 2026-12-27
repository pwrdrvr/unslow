"""Audit retained timestamps, process order and user-visible response times."""
import argparse
from collections import defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
import lzma
from math import isfinite
from pathlib import Path
from statistics import median
import sys

import application
import readiness


HERE = Path(__file__).resolve().parent
SOURCE = "50f229db936b630c423c5fb2b7facf7d5772fe31"
# Prefix of the seeds from wait_pairs.plan(), in their original order.
SEEDS = (2558331629, 2808561458, 2170798996, 440440538, 1292012887, 319645064,
         2028990437, 2077579085)
PERIOD = 10_400_000
MS = 1_000_000
SHAPES = ("long_first", "short_first", "mixed")
ORIGINS = ("outside", "worker")
CLOCKS = ("lag", "submission", "write", "write_wake", "wake_poll", "poll",
          "reader", "jobs", "complete", "due_complete", "long_wait", "short_wait",
          "long_response", "short_response")
TOTALS = ("waves", "submit_over_ms", "without_prior_overrun", "reader_over_ms",
          "wake_over_ms", "overran_period")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify_source(source):
    """Load the original scoring functions only from the pinned input set."""
    sys.path.insert(0, str(HERE.parent))
    import stage
    check(stage.REV == SOURCE and len(list(stage.sources(source))) == 401,
          "upstream source inventory")
    sys.path.insert(0, str(source / "benches/scheduler"))


def parse(raw, groups=160):
    """Verify the upstream job and socket contracts and keep all clock marks."""
    lines = csv.reader(raw.decode("ascii").splitlines())
    waves = []
    order = []
    for group in range(groups):
        pending = set(range(6))
        shuffled = None
        for i in range(6 * group, 6 * group + 6):
            jobs = []
            previous = 0
            for pos in range(24):
                index, cell_id, slot, task, submit, start, done = map(int, next(lines))
                if pos == 0:
                    check(cell_id in pending, "missing or repeated cell")
                    pending.remove(cell_id)
                    cell = cell_id
                check((index, cell_id, slot) == (i, cell, pos), "job order")
                check(previous <= submit <= start < done, "job timeline")
                previous = submit
                jobs.append((task, submit, start, done))
            x, c, label, *rest = next(lines)
            check((int(x), int(c), label) == (i, cell, "io"), "reader row")
            lag, write, wake, poll, end = map(int, rest)
            check(lag >= 0 and previous <= write <= wake <= poll <= end, "read timeline")
            ids = tuple(j[0] for j in jobs)
            expected = tuple(range(24))
            check(tuple(sorted(ids)) == expected, "job IDs")
            if cell % 3 == 2:
                if shuffled is None:
                    shuffled = ids
                check(shuffled == ids, "identical shuffle")
            else:
                check(ids == (expected if cell % 3 == 0 else expected[12:] + expected[:12]),
                      "submission order")
            order.append((cell, ids))
            waves.append((cell, jobs, lag, write, wake, poll, end))
    check(next(lines, None) is None, "trailing data")
    return order, waves


def series(root, study):
    log = list(map(json.loads, (root / "log.jsonl").read_text().splitlines()))
    schedule = {"original": readiness, "application": application}[study]
    binaries = {}
    reference = None
    last_end = 0
    for i, (receipt, expected) in enumerate(zip(log, schedule.plan(SEEDS), strict=True)):
        _, _, position, arm = expected
        check(tuple(receipt[k] for k in ("block", "seed", "pos", "arm")) == expected, "plan")
        check(receipt["platform"] == "linux" and receipt["source"] == SOURCE, "source")
        code = receipt["binary"]
        check(binaries.setdefault(arm, code) == code and len(bytes.fromhex(code)) == 32
              and len(set(binaries.values())) == len(binaries), "binary")
        check(0 <= receipt["steal_ticks"] <= receipt["host_ticks"] and receipt["host_ticks"] > 0,
              "guest ticks")
        for k in ("user", "sys", "wall", "vol", "invol"):
            check(isfinite(receipt[k]) and receipt[k] >= 0, "process counters")
        check(receipt["wall"] >= 959 * PERIOD / 1e9 and receipt["user"] > 0, "duration")
        if study == "application":
            check(last_end < receipt["before_ns"] < receipt["after_ns"], "process chronology")
            last_end = receipt["after_ns"]
        raw = lzma.decompress((root / "times" / f"{i:02}.csv.xz").read_bytes())
        check(sha256(raw).hexdigest() == receipt["sha256"], "trace digest")
        order, waves = parse(raw)
        if position == 0:
            reference = order
        check(order == reference, "matched arrival permutations")
        yield receipt, waves


def windows(waves):
    previous_overrun = False
    for cell, jobs, lag, write, wake, poll, end in waves:
        last_job = max(x[3] for x in jobs)
        complete = max(last_job, end)
        due = lag + complete
        first = lag + jobs[0][1]
        clocks = dict(lag=[lag], submission=[first], write=[write], write_wake=[wake - write],
                      wake_poll=[poll - wake], poll=[end - poll], reader=[end - write],
                      jobs=[last_job], complete=[complete], due_complete=[due])
        counts = dict(waves=1, submit_over_ms=first > MS,
                      without_prior_overrun=first > MS and not previous_overrun,
                      reader_over_ms=end - write > MS, wake_over_ms=poll - wake > MS,
                      overran_period=due > PERIOD)
        for name, ids in [("long", range(12)), ("short", range(12, 24))]:
            clocks[name + "_wait"] = [s - q for t, q, s, _ in jobs if t in ids]
            clocks[name + "_response"] = [e - q for t, q, _, e in jobs if t in ids]
        yield ORIGINS[cell // 3], SHAPES[cell % 3], counts, clocks
        # Compare adjacent waves before filtering by shape or origin.
        previous_overrun = counts["overran_period"]


def quantiles(samples):
    data = sorted(samples)
    return {key: data[(len(data) * q - 1) // 1000] for q, key in
            [(500, "p50"), (950, "p95"), (990, "p99"), (999, "p999"), (1000, "max")]}


def observations(receipt, waves):
    counts = defaultdict(lambda: defaultdict(int))
    times = defaultdict(lambda: defaultdict(list))
    for origin, mode, tally, stamps in windows(waves):
        for shape in ("all", mode):
            key = origin, shape
            for k in TOTALS:
                counts[key][k] += tally[k]
            for k in CLOCKS:
                times[key][k].extend(stamps[k])
    for origin in ORIGINS:
        for shape in ("all", *SHAPES):
            key = origin, shape
            row = dict(block=receipt["block"], arm=receipt["arm"], origin=origin, shape=shape,
                       **counts[key])
            check(row["waves"] == (480 if shape == "all" else 160), "missing waves")
            for metric, samples in times[key].items():
                for name, value in quantiles(samples).items():
                    row[f"{metric}_{name}_ns"] = value
            yield row


def summary(rows):
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["origin"], r["shape"], r["arm"]].append(r)
    for (origin, shape, arm), group in grouped.items():
        out = dict(origin=origin, shape=shape, arm=arm, processes=len(group))
        for k in TOTALS:
            out[k] = sum(r[k] for r in group)
        for clock in CLOCKS:
            for level in ("p50", "p99", "max"):
                key = clock + "_" + level
                out[key + "_us"] = median(r[key + "_ns"] for r in group) / 1000
        yield out


def paired(rows):
    grouped = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        grouped[row["origin"], row["shape"]][row["block"]][row["arm"]] = row
    for (origin, shape), blocks in grouped.items():
        if shape != "all":
            continue
        names = list(next(iter(blocks.values())))
        for name in names:
            if name == "base":
                continue
            for metric in ("reader_over_ms", "wake_over_ms",
                           *(c + "_" + level + "_ns" for c in CLOCKS for level in ("p50", "p99"))):
                pairs = [(runs["base"][metric], runs[name][metric]) for runs in blocks.values()]
                valid = [100 * (r / l - 1) for l, r in pairs if l]
                ratios = valid if len(valid) == len(pairs) else []
                yield dict(origin=origin, arm=name, metric=metric, blocks=len(pairs),
                           lower=sum(b < a for a, b in pairs), higher=sum(b > a for a, b in pairs),
                           change_pct=round(median(ratios), 5) if ratios else "",
                           min_pct=round(min(ratios), 5) if ratios else "",
                           max_pct=round(max(ratios), 5) if ratios else "")


def table(values):
    data = list(values)
    buffer = StringIO()
    writer = csv.DictWriter(buffer, fieldnames=data[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)
    return buffer.getvalue().encode()


def audit(directory, study, save=False, upstream=None):
    measures = []
    count = ops = 0
    if upstream:
        verify_source(upstream)
        import wait_pairs
        check(tuple(r["seed"] for r in wait_pairs.plan() if r["arm"] == "A")[:8] == SEEDS,
              "upstream seeds")
    for i, (receipt, waves) in enumerate(series(directory, study)):
        part = list(observations(receipt, waves))
        if upstream:
            with lzma.open(directory / "times" / f"{i:02}.csv.xz", "rt") as f:
                _, stats = wait_pairs.parse(csv.reader(f))
            for row in part:
                if row["shape"] == "all":
                    continue
                key = ("local" if row["origin"] == "worker" else "remote", row["shape"])
                for family, metric, field in [
                    ("long", "wait_us", "long_wait"), ("long", "response_us", "long_response"),
                    ("short", "wait_us", "short_wait"), ("short", "response_us", "short_response"),
                    ("io", "wake_to_poll_us", "wake_poll"), ("io", "write_to_wake_us", "write_wake"),
                    ("io", "poll_us", "poll"), ("wave", "lag_us", "lag"),
                    ("wave", "duration_us", "jobs")]:
                    for pct in ("p50", "p95", "p99", "max"):
                        check(stats[key + (family, metric, pct)] == row[f"{field}_{pct}_ns"] / 1000,
                              "upstream timestamp mismatch")
        measures.extend(part)
        count += len(waves)
        ops += sum(len(wave[1]) for wave in waves)
    for name, data in [("processes", measures), ("summary", summary(measures)), ("pairs", paired(measures))]:
        path = directory / (name + ".csv")
        content = table(data)
        if save:
            path.write_bytes(content)
        else:
            check(content == path.read_bytes(), name)
    print(study, count, "completed reads,", ops, "completed CPU jobs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=("original", "application"))
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--write", action="store_true", help="generate derived tables")
    parser.add_argument("--upstream", type=Path, help="verified source tree with benches/scheduler")
    args = parser.parse_args()
    audit(args.directory or HERE / args.study, args.study, args.write, args.upstream)
