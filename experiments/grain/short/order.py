"""Check task identities and observe the issuer's first three subsequent polls."""
import argparse
from collections import Counter, defaultdict
import csv
from itertools import product
import json
from pathlib import Path
import subprocess

from review import HERE, archive, grain, render, require

INITIAL = (1 << 64) - 1
CASES = tuple(product(("base", "sampled", "recent"), ("stampgroup", "stampmix"),
                      (120, 128, 129, 130, 132, 135, 136)))


def spec(program):
    return grain.PROFILES["costly" if program == "stampgroup" else "alternating"]


def inspect(case, data):
    arm, program, width = case
    jobs, _, rounds, checksum = spec(program)
    row, events = data["row"], data["events"]
    require((data["arm"], data["binary"]) == (arm, program), "trace build")
    expected = dict(engine="unslow1", case="fanout", budget=8, workers=8, owners=8, clients=1,
                    width=width, jobs=jobs, rounds=rounds, checksum=checksum)
    for field, value in expected.items():
        require(row[field] == str(value), f"trace {field}")
    grain.validate_process(row, jobs, width, 8, "unslow1", host_ticks=False)
    waves = defaultdict(list)
    last = 0
    for event in events:
        kind, index, offset, length, thread, start, duration = event
        require(kind in ("child", "producer", "issued"), "unknown event")
        require(min(offset, length, thread, duration) >= 0, "negative field")
        require(last <= start and start + duration <= int(row["wall_ns"]), "clock order")
        last = start
        if kind == "producer":
            require(offset == length == 0, "unexpected producer payload")
        waves[index].append(event)
    initial = waves.pop(INITIAL)
    require(len(initial) == 1 and initial[0][0] == "producer", "initial poll")
    require(set(waves) == set(range(0, jobs, width)), "missing wave")
    require(len(events) == len(waves) + int(row["polls"]), "poll count")

    prefixes = Counter()
    for index, batch in waves.items():
        issue, = (x for x in batch if x[0] == "issued")
        size = min(jobs - index, width)
        require(issue[2] == issue[6] == 0 and issue[3] == size, "issued payload")
        children = sorted((z[2], z[3]) for z in batch if z[0] == "child")
        require(children == [(i, min(8, size-i)) for i in range(0, size, 8)], "child identity")
        if size == width:
            local = [e for e in batch if e[0] != "issued" and e[4] == issue[4] and e[5] >= issue[5]]
            prefix = tuple(f"{e[2]}/{e[3]}" if e[0] == "child" else "R" for e in local[:3])
            prefixes[prefix] += 1
    return len(waves), len(events), prefixes


def replay(f):
    for case, line in zip(CASES, f, strict=True):
        waves, events, prefixes = inspect(case, json.loads(line))
        yield dict(arm=case[0], program=case[1], width=case[2], waves=waves, events=events,
                   full_waves=sum(prefixes.values()),
                   sequences=" | ".join(f"{' '.join(k)} = {v}" for k, v in sorted(prefixes.items())))


def collect(path, root):
    with path.open("x") as out:
        for arm, program, width in CASES:
            jobs, _, rounds, _ = spec(program)
            exe = root / arm / "target/release/examples" / program
            cmd = ["taskset", "-c", "0-7", str(exe), "unslow1", "fanout", "8", str(jobs),
                   "1", str(width), str(rounds)]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
            row, = csv.DictReader(result.stdout.splitlines())
            events = [[op, *map(int, fields)] for op, *fields in csv.reader(result.stderr.splitlines())]
            data = dict(arm=arm, binary=program, row=row, events=events)
            out.write(json.dumps(data, separators=(",", ":")) + "\n")
            out.flush()
            inspect((arm, program, width), data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--collect", type=Path)
    parser.add_argument("--builds", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.collect:
        if not args.builds or args.input:
            parser.error("collect with --builds")
        collect(args.collect, args.builds)
        args.input = args.collect
    if args.input and args.check:
        parser.error("only historical data must match order.csv")
    with args.input.open() if args.input else archive("order.jsonl") as f:
        rows = list(replay(f))
    if args.check:
        require(render(rows) == (HERE / "order.csv").read_text(), "trace summary differs")
        print(f"Verified {len(rows)} launches, {sum(x['waves'] for x in rows)} waves, "
              f"{sum(x['events'] for x in rows)} events")
    else:
        print(render(rows), end="")


if __name__ == "__main__":
    main()
