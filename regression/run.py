"""Run balanced, fixed-work scheduler comparisons. Use --plan before timing."""
import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import signal
import subprocess
import sys
import time

import checkout
from workloads import HTTP, SUITES, arms, expected

ROOT = Path(__file__).resolve().parent
BINS = ROOT / "target/release"
HERE = BINS / "build.json"
SCHEMA = 1


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def capture(cmd, limit=90, env=None):
    if "CODEX_THREAD_ID" in os.environ or "ANTIGRAVITY_CONVERSATION_ID" in os.environ:
        return checkout.measure(cmd, limit, cwd=ROOT, env=env)
    # Also bound the child HTTP server when running outside Federation.
    with subprocess.Popen(cmd, cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=limit)
        except BaseException:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            raise
        if proc.returncode:
            raise RuntimeError((cmd, err))
    return out, err


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files():
    candidates = [ROOT / "README.md", ROOT / "Cargo.lock", ROOT / "Cargo.toml", ROOT.parent / "Cargo.toml",
                  ROOT.parent / "examples/shared/usage.rs"]
    for base in (ROOT, ROOT.parent):
        candidates.extend((base / "src").rglob("*.rs"))
    return {str(path.relative_to(ROOT.parent)): digest(path) for path in sorted(candidates)}


def binaries():
    return {name: digest(BINS / name) for name in ("matrix", "http")}


def build():
    sources = files()
    env = dict(os.environ, CARGO_TARGET_DIR=str(BINS.parent))
    _, log = capture(["cargo", "build", "--locked", "--release", "--bins"], 600, env)
    print(log, file=sys.stderr)
    require(sources == files(), "sources changed during build")
    try:
        rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                      text=True, stderr=subprocess.DEVNULL).strip()
    except subprocess.CalledProcessError:
        rev = None
    meta = dict(source=sources, binaries=binaries(), revision_at_build=rev,
                rustc=subprocess.check_output(["rustc", "-Vv"], text=True).strip(),
                rustflags=env.get("RUSTFLAGS", ""))
    HERE.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def stamps():
    return [(s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
            for s in ((BINS / name).stat() for name in ("matrix", "http"))]


def fingerprint():
    info = json.loads(HERE.read_text())
    require(files() == info["source"], "changed sources or lockfile, rebuild")
    require(binaries() == info["binaries"], "changed executable, rebuild")
    return info


def host():
    meta = dict(os=platform.system(), release=platform.release(), arch=platform.machine(),
                cpus=os.cpu_count())
    if sys.platform == "darwin":
        for key in ("machdep.cpu.brand_string", "hw.physicalcpu", "hw.perflevel0.physicalcpu",
                    "hw.perflevel1.physicalcpu"):
            value = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True)
            if not value.returncode:
                meta[key] = value.stdout.strip()
    if sys.platform.startswith("linux"):
        meta["affinity"] = sorted(os.sched_getaffinity(0))
        path = Path("/sys/fs/cgroup/cpu.max")
        if path.exists():
            meta["cpu.max"] = path.read_text().strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith(("model name", "Hardware")):
                meta["model"] = line.partition(":")[2].strip()
                break
    return meta


def cpu_snapshot(path=Path("/proc/stat")):
    """Linux aggregate CPU ticks, including steal. Guest fields overlap user time."""
    if sys.platform != "linux":
        return None
    try:
        with path.open() as f:
            fields = f.readline().split()
        if len(fields) >= 9 and fields[0] == "cpu":
            return tuple(map(int, fields[1:9]))
    except (ValueError, OSError):
        pass
    return None


def cpu_interval(start, end):
    if start is None or end is None:
        return None
    delta = [b - a for a, b in zip(start, end)]
    if min(delta) < 0 or not sum(delta):
        return None
    return dict(ticks=sum(delta), steal=delta[-1])


def plan(spec):
    known = [f"{s}/{c}" for s, cases in SUITES.items() for c in cases]
    for pattern in spec["select"]:
        require(any(fnmatch.fnmatchcase(k, pattern) for k in known), f"unknown case {pattern}")
    jobs = []
    for name in known:
        if not any(fnmatch.fnmatchcase(name, pattern) for pattern in spec["select"]):
            continue
        s, c = name.split("/")
        for n in ([1] if s == "control" else spec["workers"]):
            group = arms(s, c, n)
            if spec["arms"]:
                group = [a for a in group if a in spec["arms"]]
                if not group:
                    continue
            if spec["smoke"]:
                rounds = 4 if s == "probe" and c in ("burst", "tiny") else 2
            else:
                rounds = max(1, round(SUITES[s][c] * spec["scale"]))
            jobs.append(dict(suite=s, case=c, workers=n, rounds=rounds, arms=group))
    require(jobs, "no selected cases")
    require(set(spec["arms"]) <= {a for j in jobs for a in j["arms"]}, "unavailable arm")
    return jobs


def schedule(spec):
    rng = random.Random(spec["seed"])
    jobs = plan(spec)
    for block in range(spec["blocks"]):
        for j in rng.sample(jobs, len(jobs)):
            if block % 2 == 0:
                rng.shuffle(j["arms"])
            else:
                j["arms"].reverse()
            yield dict(j, block=block, arms=j["arms"].copy())


def decode_http(out, err, key):
    row = json.loads(out)
    stats = {}
    for line in err.splitlines():
        k, v = line.split(" ", 1)
        require(k not in stats, "duplicate service stats")
        stats[k] = json.loads(v)
    label, rate, lanes = HTTP[key["case"]]
    fields = {"usage", "p95", "p999", "driver_cpu", "pulse", "spin"}
    if label.startswith("bounded-"):
        fields.add("dropped")
    require(set(stats) == fields and not stats["spin"] and not stats["pulse"], "HTTP controls")
    user, system, vol, invol = stats["usage"]
    return dict(key, rate=rate, connections=lanes, offered=lanes * key["rounds"],
                ops=row["count"], dropped=stats.get("dropped", 0), wall_ns=row["elapsed_ns"],
                server_cpu_ns=row["cpu_ns"], driver_cpu_ns=stats["driver_cpu"],
                late99_ns=row["start_late_p99_ns"], user_us=user, sys_us=system,
                voluntary=vol, involuntary=invol, switches=vol + invol,
                primary=dict(count=row["count"], p50_ns=row["p50_ns"], p95_ns=stats["p95"],
                             p99_ns=row["p99_ns"], p999_ns=stats["p999"], max_ns=row["max_ns"]))


def check_row(row, key):
    require(all(row[k] == v for k, v in key.items()), f"wrong job {key}")
    s, c, n, rounds = (key[k] for k in ("suite", "case", "workers", "rounds"))
    counts = []
    for field in ("primary", "secondary"):
        data = row.get(field)
        if data is None:
            counts.append(0)
            continue
        tails = [data[k] for k in ("p50_ns", "p95_ns", "p99_ns", "p999_ns", "max_ns")]
        require(all(type(v) is int and v >= 0 for v in tails)
                and tails == sorted(tails), "invalid percentiles")
        require(data["count"] > 0, "empty tail")
        counts.append(data["count"])
    require(row["wall_ns"] > 0 and row["ops"] > 0, "missing work")
    for k in ("user_us", "sys_us", "voluntary", "involuntary", "switches", "mach_calls", "unix_calls"):
        if row.get(k) is not None:
            require(type(row[k]) is int and row[k] >= 0, k)
    if s == "ticks":
        require(row["ops"] + row["dropped"] == row["offered"] == rounds
                and 0 <= row["late_ticks"] <= row["ops"] and 0 <= row["dropped"]
                and counts == [row["ops"], row["ops"] * 8], "tick accounting")
    elif s == "http":
        _, rate, lanes = HTTP[c]
        require(row["rate"] == rate and row["connections"] == lanes, "offered rate")
        require(row["ops"] + row["dropped"] == row["offered"] == lanes * rounds
                and counts == [row["ops"], 0] and row["dropped"] >= 0, "lost arrival")
        require(c.startswith("bounded-") or row["dropped"] == 0, "unexpected drop")
        require(0 <= row["late99_ns"] <= row["primary"]["p99_ns"], "invalid launch lag")
        require(min(row["server_cpu_ns"], row["driver_cpu_ns"]) > 0, "unresolved CPU")
    else:
        require((row["ops"], *counts) == expected(s, c, n, rounds), f"wrong counts {key}")
    if s == "churn" and "cancelled" in row:
        require(0 <= row["cancelled"] <= row["ops"] - counts[0], "cancelled results")
        require(c == "race" or row["cancelled"] == 0, "unexpected cancellation")
    if s == "backlog":
        require(0 <= row["remote_polls"] <= row["ops"] and
                min(row["rescued"], row["pre_stall"]) >= 0 and
                row["rescued"] + row["pre_stall"] <= row["ops"], "poll counts")
    if s == "bridge":
        require(len(row["result"]) == 8, "missing stream")
    if s == "probe" and c == "lanes":
        require(len(row["lanes_ns"]) == 8, "missing lane")
    if key["arm"].startswith("unslow") and s != "http":
        factor = 4 if key["arm"].split("-")[0] == "unslow4" else 1
        metrics = row["cumulative"]
        require(metrics["workers"] == n * factor, "worker multiplier")
        if s == "churn" and c in ("wide", "one", "forest", "race", "set", "yield"):
            # A stock JoinSet would send all the children to the other scheduler.
            require(metrics["spawns"] == row["ops"] + (1 if c == "one" else 12),
                    "children escaped the executor")
        if s == "probe" and c == "cancel":
            require(metrics["spawns"] == 1 + rounds * 32, "cancellation used a foreign JoinSet")
        if s == "bridge":
            require(metrics["spawns"] == 8, "unexpected bridge tasks")


def key_for(job, arm):
    return {k: job[k] for k in ("suite", "case", "workers", "rounds")} | {"arm": arm}


def validate(bundle, job):
    require(bundle["job"] == job, "unpaired or out-of-order bundle")
    if "machine_cpu" in bundle:
        counters = bundle["machine_cpu"]
        require(type(counters["ticks"]) is int and type(counters["steal"]) is int
                and counters["ticks"] > 0 and 0 <= counters["steal"] <= counters["ticks"],
                "invalid machine CPU ticks")
    rows = bundle["rows"]
    require(len(rows) == len(job["arms"]), "incomplete block")
    for row, arm in zip(rows, job["arms"]):
        check_row(row, key_for(job, arm))
    if job["suite"] in ("rayon", "bridge"):
        require(all(r["result"] == rows[0]["result"] for r in rows), "different results")


def trial(job, arm):
    key = key_for(job, arm)
    s, c, n, rounds = (key[k] for k in ("suite", "case", "workers", "rounds"))
    if s == "http":
        label, rate, lanes = HTTP[c]
        env = {k: v for k, v in os.environ.items() if not k.startswith("PROBE_")}
        env.update(PROBE_SERVICE_STATS="1", SERVER_ARM=arm)
        out, err = capture([BINS/"http", "client", label, str(n), str(lanes), str(rounds),
                            str(rate)], env=env)
        row = decode_http(out, err, key)
    else:
        out, err = capture([BINS/"matrix", s, c, str(n), arm, str(rounds)])
        require(not err, err)
        row = json.loads(out)
    check_row(row, key)
    return row


def read(path, *, partial=False):
    with path.open() as f:
        header = json.loads(next(f))
        require(header["schema"] == SCHEMA, "schema version")
        expected_jobs = list(schedule(header["plan"]))
        data = []
        answers = {}
        for line in f:
            require(len(data) < len(expected_jobs), "extra bundle")
            bundle = json.loads(line)
            validate(bundle, expected_jobs[len(data)])
            for row in bundle["rows"]:
                if "result" in row:
                    k = row["suite"], row["case"]
                    require(answers.setdefault(k, row["result"]) == row["result"], "result changed")
            data.append(bundle)
        require(partial or len(data) == len(expected_jobs), "unfinished experiment")
    return header, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--select", nargs="+", default=["*/*"], metavar="SUITE/CASE")
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 4, 8])
    parser.add_argument("--arms", nargs="+", default=[])
    parser.add_argument("--blocks", type=int, default=12)
    parser.add_argument("--scale", type=float, default=1)
    parser.add_argument("--seed", type=int, default=261226)
    args = parser.parse_args()
    spec = {k: v for k, v in vars(args).items() if k not in ("path", "build", "plan", "resume")}
    if args.smoke:
        spec["blocks"] = 1
    require(args.scale > 0 and min(args.workers) > 0 and spec["blocks"] > 0, "nonpositive sizes")
    require(len(set(args.workers)) == len(args.workers), "duplicate worker count")
    jobs = list(schedule(spec))
    if args.plan:
        print(json.dumps(plan(spec), indent=2))
        print(f"{len(jobs)} bundles, {sum(len(j['arms']) for j in jobs)} trials", file=sys.stderr)
        return
    if args.build:
        build()
        if not args.path:
            return
    if not args.path:
        parser.error("supply a JSONL output path")
    header = dict(schema=SCHEMA, plan=spec, build=fingerprint(), host=host(),
                  runner={p.name: digest(p) for p in (ROOT / "run.py", ROOT / "checkout.py",
                                                       ROOT / "workloads.py")})
    initial = stamps()
    path = args.path
    path.parent.mkdir(parents=True, exist_ok=True)
    pos = 0
    if args.resume:
        old, done = read(path, partial=True)
        require(old == header, "resume requires same host, plan, programs and runner")
        pos = len(done)
    with path.open("a" if args.resume else "x") as f:
        if not args.resume:
            print(json.dumps(header, separators=(",", ":")), file=f, flush=True)
        for i, job in enumerate(jobs[pos:], pos + 1):
            print(f"{i}/{len(jobs)} {job}", file=sys.stderr, flush=True)
            before = cpu_snapshot()
            bundle = dict(job=job, started_ns=time.time_ns(),
                          rows=[trial(job, arm) for arm in job["arms"]])
            interval = cpu_interval(before, cpu_snapshot())
            if interval:
                bundle["machine_cpu"] = interval
            validate(bundle, job)
            require(stamps() == initial, "binary changed")
            print(json.dumps(bundle, separators=(",", ":")), file=f, flush=True)
    require(fingerprint() == header["build"], "build changed")
    read(path)


if __name__ == "__main__":
    main()
