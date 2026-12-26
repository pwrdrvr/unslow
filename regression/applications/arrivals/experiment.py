"""Compare fixed scheduled arrivals under different application dependencies."""
import argparse
import csv
import itertools
import json
import os
from pathlib import Path
import random
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from report import comparison  # noqa: E402
from run import BINS, capture, digest, files, host, require  # noqa: E402

EXE = BINS / "examples/arrivals"
INFO = EXE.with_suffix(".json")
ARMS = ("tokio", "tokio4", "unslow", "unslow4")
PATHS = ("clean", "serial", "ordered", "independent", "isolated")
LOADS = (25, 80)
STREAMS = 4
STEPS = 128_000
SEED = 261244
BLOCK = 64
MASK = 2**64 - 1


def sources():
    paths = [ROOT / "examples/arrivals.rs", ROOT / "examples/arrivals/flow.rs"]
    return files() | {str(p.relative_to(ROOT.parent)): digest(p) for p in paths}


def build():
    before = sources()
    env = dict(os.environ, CARGO_TARGET_DIR=str(BINS.parent))
    _, log = capture(["cargo", "build", "--release", "--locked", "--example", "arrivals"], 600, env)
    print(log, file=sys.stderr)
    require(before == sources(), "source changed while building")
    info = dict(inputs=before, executable=digest(EXE), rustc=capture(["rustc", "-Vv"])[0].strip(),
                flags=env.get("RUSTFLAGS", ""), revision=capture(["git", "rev-parse", "HEAD"])[0].strip())
    INFO.write_text(json.dumps(info, sort_keys=True) + "\n")


def schedule(blocks, serial_ns):
    # Reverse each complete order, including the order of the loads.
    rng = random.Random(SEED)
    order = list(itertools.product(LOADS, ARMS, PATHS))
    for block in range(blocks):
        if block % 2 == 0:
            rng.shuffle(order)
        sequence = reversed(order) if block % 2 else order
        for position, (load, engine, path) in enumerate(sequence):
            yield dict(block=block, position=position, load=load, engine=engine,
                       path=path, period_ns=round(serial_ns * 100 / load))


def rotate(x, bits):
    return ((x << bits) & MASK) | (x >> (64 - bits))


def oracle(jobs):
    # Independent evaluation once per complete file. Precompute the 17
    # periodic answers, then include every distinct request ID in order.
    answers = []
    for seed in range(1, 18):
        x = seed
        for _ in range(STEPS):
            x = rotate((x * 0x9E3779B97F4A7C15) & MASK, 13)
        answers.append(x)
    value = 0
    for i in range(jobs):
        value = (rotate(value, 7) + (answers[i % 17] ^ i)) & MASK
    return value


def validate(row, key, waves, sig):
    require(all(row[k] == v for k, v in key.items()), "schedule or period changed")
    jobs = waves * STREAMS
    require(row["waves"] == waves and row["jobs"] == jobs and row["steps"] == STEPS, "work changed")
    require(row["digest"] == sig, "wrong answer")
    marked = waves // BLOCK
    delay = key["path"] not in ("clean", "serial")
    require(row["hold_ns"] == (5_000_000 if delay else 0), "changed delay")
    require(row["wall_ns"] >= (waves-1) * row["period_ns"], "schedule shortened")
    require(row["user_us"] + row["sys_us"] > 0, "missing CPU")
    counts = dict(marked=marked, ordinary=jobs-marked, followers=8*marked, peers=24*marked,
                  release=jobs, receiver=jobs, dispatch=jobs)
    for name, count in counts.items():
        d = row[name]
        require(d["count"] == count and 0 <= d["over_1ms"] <= count, name + " count")
        times = [d[k + "_ns"] for k in ["p50", "p95", "p99", "p999", "max"]]
        require(times == sorted(times) and times[0] >= 0, name + " tails")
        require(times[-1] <= d["total_ns"] <= times[-1] * count, name + " total")
    require(not delay or row["marked"]["p50_ns"] >= row["hold_ns"], "missing hold")
    require(0 <= row["overtook"] <= row["sent_before"] <= row["due_before"] <= 8*marked,
            "impossible completion order")
    require(row["path"] not in ("ordered", "serial") or row["overtook"] == 0, "serial overtaking")


def measure(output, smoke):
    info = json.loads(INFO.read_text())
    require(info["inputs"] == sources() and digest(EXE) == info["executable"], "rebuild first")
    cal = json.loads(capture([str(EXE), "calibrate"])[0])
    h = dict(schema=1, build=info, host=host(), calibration=cal,
             runner={p.name: digest(p) for p in [Path(__file__), ROOT/"run.py", ROOT/"checkout.py"]},
             smoke=smoke, blocks=1 if smoke else 8, waves=64 if smoke else 512, seed=SEED)
    output.parent.mkdir(parents=True, exist_ok=True)
    seq = schedule(h["blocks"], cal["serial_ns"])
    with output.open("x") as f:
        print(json.dumps(h), file=f, flush=True)
        for key in seq:
            args = (key["engine"], key["path"], h["waves"], key["period_ns"])
            row = json.loads(capture([str(EXE), *map(str, args)], 15)[0])
            row.update({k: key[k] for k in ("block", "position", "load")})
            print(json.dumps(row), file=f, flush=True)
        require(info["inputs"] == sources() and digest(EXE) == info["executable"], "changed during run")


def read(path):
    with path.open() as f:
        header = json.loads(next(f))
        rows = list(map(json.loads, f))
    h = header
    require(h["schema"] == 1 and h["seed"] == SEED and type(h["smoke"]) is bool, "schema")
    size = (1, 64) if h["smoke"] else (8, 512)
    require((h["blocks"], h["waves"]) == size, "wrong size")
    cal = h["calibration"]
    require(cal["steps"] == STEPS and len(cal["samples"]) == 9
            and median(cal["samples"]) == cal["serial_ns"] > 0, "calibration")
    sig = oracle(h["waves"] * STREAMS)
    for row, key in zip(rows, schedule(h["blocks"], cal["serial_ns"]), strict=True):
        validate(row, key, h["waves"], sig)
    return h, rows


def metrics(r):
    cpu_ns = 1000 * (r["user_us"] + r["sys_us"])
    return dict(cpu=cpu_ns/r["jobs"], total_cores=cpu_ns/r["wall_ns"],
                elapsed_over_schedule=r["wall_ns"]/(r["waves"] * r["period_ns"]),
                p50=r["ordinary"]["p50_ns"], p99=r["ordinary"]["p99_ns"],
                over_ms_pct=100*r["ordinary"]["over_1ms"]/r["ordinary"]["count"],
                release99=r["release"]["p99_ns"], receiver99=r["receiver"]["p99_ns"],
                dispatch99=r["dispatch"]["p99_ns"], follower50=r["followers"]["p50_ns"],
                peer99=r["peers"]["p99_ns"], switches=r["switches"]/r["jobs"])


def contrasts():
    for load in LOADS:
        for path in PATHS:
            for arm in ARMS[1:]:
                yield load, "executor", ("tokio", path), (arm, path)
            for arm in ("tokio", "unslow"):
                yield load, "workers", (arm, path), (arm + "4", path)
        for arm in ARMS:
            for base, target in [("serial", "ordered"), ("clean", "independent"),
                                 ("ordered", "independent"), ("independent", "isolated")]:
                yield load, "path", (arm, base), (arm, target)


def report(h, rows):
    groups = {(r["load"], r["engine"], r["path"], r["block"]): r for r in rows}
    for load, basis, base, target in contrasts():
        def collect(arm):
            return [groups[(load, *arm, i)] for i in range(h["blocks"])]
        a, b = collect(base), collect(target)
        pairs = [(metrics(i), metrics(j), j["position"] > i["position"]) for i, j in zip(a, b)]
        out = dict(load=load, basis=basis, reference="/".join(base), target="/".join(target),
                   blocks=h["blocks"], period_ns=b[0]["period_ns"], smoke=h["smoke"])
        for k in pairs[0][0]:
            for side, prefix in enumerate(("base_", "")):
                out[prefix+k] = median(pair[side][k] for pair in pairs)
        for k in ["cpu", "p50", "p99", "follower50", "peer99"]:
            result = comparison(pairs, k, 5 if k == "cpu" else 10)
            for stat in ("delta", "lo", "hi", "first", "last", "decision"):
                out[k+"_"+stat] = result.get(stat)
        for group, prefix in [(a, "base_"), (b, "")]:
            for field in ["due_before", "sent_before", "overtook"]:
                out[prefix+field] = sum(r[field] for r in group)
        out["followers"] = sum(r["followers"]["count"] for r in b)
        yield {k: round(value, 6) if isinstance(value, float) else value for k, value in out.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    if args.report and (args.build or args.smoke):
        parser.error("use --report with an existing capture")
    if args.build:
        build()
    if args.file is None:
        if not args.build:
            parser.error("supply an output file")
        return
    if not args.report:
        measure(args.file, args.smoke)
    h, rows = read(args.file)
    results = list(report(h, rows))
    out = csv.DictWriter(sys.stdout, results[0].keys(), lineterminator="\n")
    out.writeheader()
    out.writerows(results)
    print(len(rows), "validated processes", digest(args.file), file=sys.stderr)


if __name__ == "__main__":
    main()
