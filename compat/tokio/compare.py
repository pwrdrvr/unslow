"""Run frozen clients in a Linux guest or under the upstream Mac checkout guard."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import random
import resource
import signal
import subprocess
import sys
import tempfile
import time

from audit import ARMS, sha
from smoke import check, read_links
from stage import HERE, REV, sources

BALANCE = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
VARIANTS = (("stock", "probe"), ("owner", "probe"), ("stock", "narrow"), ("owner", "narrow"))


def ticks():
    if sys.platform == "linux":
        with Path("/proc/stat").open() as stream:
            totals = [int(x) for x in stream.readline().split()[1:9]]
        return sum(totals), totals[7]
    return 0, 0


def guest(command, env, limit):
    with subprocess.Popen(command, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            out, err = child.communicate(timeout=limit)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        if child.returncode:
            raise RuntimeError((command, child.returncode, err[-640:]))
        return out, err


def measure(command, env, limit):
    import checkout
    total, steal = ticks()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    if sys.platform == "darwin":
        out, err = checkout.measure(command, limit, env=env)
    else:
        out, err = guest(command, env, limit)
    wall = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    new, stolen = ticks()
    check(0 <= stolen - steal <= new - total, "clock discontinuity")
    return out, err, dict(platform=sys.platform, wall=wall,
                          user=after.ru_utime - before.ru_utime, sys=after.ru_stime - before.ru_stime,
                          vol=after.ru_nvcsw - before.ru_nvcsw, invol=after.ru_nivcsw - before.ru_nivcsw,
                          host_ticks=new - total, steal_ticks=stolen - steal)


def plan(suite, widths, cases, reps, offset, seed):
    rng = random.Random(seed)
    for rep in range(reps + offset):
        cells = [(i, j) for i in range(len(cases)) for j in range(len(widths))]
        rng.shuffle(cells)
        if rep < offset:
            continue
        for i, j in cells:
            phase = i + j + rep
            if suite == "edits":
                arms = [VARIANTS[k] for k in BALANCE[phase % 4]]
            else:
                arms = [(a, "probe") for a in (ARMS if phase % 2 == 0 else reversed(ARMS))]
            for position, (arm, code) in enumerate(arms):
                yield rep, widths[j], cases[i], arm, code, position


def http_stats(service, err, n):
    # Our unchanged client has tokio_unstable enabled in both builds.
    # It prints one runtime summary after the server's timed interval.
    # Upstream decode() accepts either no summary or a full event trace.
    # Keep the extra summary and validate the ordinary fields separately.
    fields = {}
    for line in err.splitlines():
        key, value = line.split(" ", 1)
        check(key not in fields, f"duplicate {key}")
        fields[key] = value
    check(set(fields) == {"usage", "runtime", "p95", "p999", "driver_cpu", "pulse", "spin"},
          "unexpected service diagnostics")
    check(fields["pulse"] == fields["spin"] == "false", "arrival overrides")
    summary = json.loads(fields.pop("runtime"))
    workers, ready, remote = summary
    check(len(workers) == n and all(len(row) == 7 and min(row) >= 0 for row in workers)
          and min(ready, remote) >= 0, "invalid runtime metrics")
    other = "\n".join(f"{k} {v}" for k, v in fields.items())
    return dict(runtime=summary, **service.decode(other, n, "stock"))


def run_one(suite, bins, codes, job, scale, quick):
    import matrix
    import gate
    import service
    rep, n, case, arm, code, pos = job
    executable = bins[arm, code]
    initial = dict(variant="base" if arm == "stock" else "candidate", rep=rep,
                   position=pos, flavor=code, binary_sha256=codes[arm, code], source=REV)
    env = dict(os.environ)
    if suite == "criterion":
        with tempfile.TemporaryDirectory() as tmp:
            env["CRITERION_HOME"] = tmp
            cmd = [executable, "--bench", "--noplot"]
            if quick:
                cmd += ["--warm-up-time", "1", "--measurement-time", "2", "--sample-size", "30"]
            _, _, usage = measure(cmd, env, 300)
            for name in matrix.CRITERION:
                file = Path(tmp, name, "new", "estimates.json")
                ns = json.loads(file.read_text())["median"]["point_estimate"]
                # All seven estimates use the same surrounding process.
                row = dict(**initial, case=name, n=n, criterion_ns=ns, quick=quick, **usage)
                gate.metrics(row)
                yield row
    elif suite == "http":
        name, rate, lanes = case
        env["PROBE_SERVICE_STATS"] = "1"
        cmd = [bins["stock", "probe"], executable, name, str(n), str(lanes),
               str(service.per_lane(rate, lanes, False)), str(rate)]
        out, err, usage = measure(cmd, env, 90)
        row = dict(**initial, case=name, workers=n, rate=rate, lanes=lanes, smoke=False,
                   client_sha256=codes["stock", "probe"],
                   **json.loads(out), **http_stats(service, err, n), **usage)
        service.costs(row)
        yield row
    else:
        rounds = max(1, round((matrix.ROUNDS | matrix.FOCUSED)[case] * scale))
        out, err, usage = measure([executable, case, str(n), str(rounds)], env, max(120, 120 * scale))
        check(not err, f"{case} unexpected stderr {err[:240]}")
        row = dict(**initial, case=case, n=n, rounds=rounds, no_lifo=False, event_interval=61,
                   **json.loads(out), **usage)
        if case == "paced":
            row["transport"] = "uds"
        check((row["ops"], row["samples"], row["secondary"]) == matrix.expected(case, rounds),
              "incorrect work")
        check(len(row["workers"]) == n and row["cpu_ns"] > 0 and row["seconds"] > 0,
              "invalid process accounting")
        if case in matrix.ROUNDS:
            gate.metrics(row)
        yield row


def prepare(tree, root, suite):
    if suite == "edits":
        manifest = json.loads((root / "variants.json").read_text())
        bins = {(arm, code): root / "bin" / arm / code for arm, code in VARIANTS}
        for path in bins.values():
            check(sha(path) == manifest[str(path.relative_to(root))], "changed binary")
        for name in ("narrow.rs", "scheduler_narrow.rs", "scheduler_probe.rs"):
            src = "benches/examples/" + name
            check(sha(tree / "source" / src) == manifest[src], f"changed {name}")
        check(sha(HERE / "narrow.rs") == manifest["benches/examples/narrow.rs"], "edited helper")
        return bins
    programs = read_links(tree, root)
    kind, target = {
        "http": ("example", "scheduler_service"),
        "probes": ("example", "scheduler_probe"),
        "criterion": ("bench", "rt_multi_threaded"),
    }[suite]
    return {(arm, "probe"): programs[arm, kind, target] for arm in ARMS}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    p.add_argument("links", type=Path, help="link.py output, or the variants tree for edits")
    p.add_argument("out", type=Path)
    p.add_argument("--suite", choices=("probes", "http", "criterion", "edits"), default="probes")
    p.add_argument("--workers", type=int, nargs="+")
    p.add_argument("--cases", nargs="+")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--start-rep", type=int, default=0)
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--quick", action="store_true", help="short Criterion control only")
    p.add_argument("--seed", type=int, default=8852)
    args = p.parse_args()
    if sys.platform not in {"linux", "darwin"}:
        p.error("expected Linux guest or Mac")
    if args.start_rep < 0 or args.reps <= 0 or args.scale <= 0:
        p.error("invalid counts")
    if any(k.startswith("PROBE_") for k in os.environ):
        p.error("remove probe overrides")
    tree = args.tree.resolve()
    list(sources(tree / "source"))
    sys.path.insert(0, str(tree / "source" / "benches" / "scheduler"))
    import matrix
    import service
    suite = args.suite
    if suite != "criterion" and args.quick:
        p.error("only Criterion has a quick mode")
    if suite in ("http", "criterion") and (args.scale != 1 or args.cases):
        p.error("use full HTTP and Criterion plan")
    if suite == "edits" and args.reps % 4:
        p.error("use a multiple of four blocks for application changes")
    widths = args.workers or {"probes": matrix.WORKERS, "edits": (1, 4, 8),
                              "http": service.WORKERS, "criterion": (4,)}[suite]
    cases = args.cases or {"probes": list(matrix.ROUNDS), "edits": ["watchdog", "tighten"],
                           "http": service.CASES, "criterion": ["scheduler"]}[suite]
    if len(set(widths)) != len(widths) or min(widths) < 1 or len(set(cases)) != len(cases):
        p.error("invalid workers or duplicate cases")
    if suite == "criterion" and list(widths) != [4]:
        p.error("Criterion is fixed at four")
    if suite == "edits" and set(cases) - {"watchdog", "tighten"}:
        p.error("only the two changed applications")
    if suite == "probes" and set(cases) - (matrix.ROUNDS | matrix.FOCUSED).keys():
        p.error("unknown case")
    bins = prepare(tree, args.links.resolve(), suite)
    codes = {pair: sha(path) for pair, path in bins.items()}
    check(len(set(codes.values())) == len(bins), "binaries are identical")
    rows = 0
    counters = Counter()
    with args.out.open("x") as out:
        for job in plan(suite, widths, cases, args.reps, args.start_rep, args.seed):
            for row in run_one(suite, bins, codes, job, args.scale, args.quick):
                print(json.dumps(row, sort_keys=True, separators=(",", ":")), file=out, flush=True)
                counters[row["variant"], row["flavor"]] += 1
                rows += 1
    check(rows == len(cases) * len(widths) * len(bins) * args.reps *
          (len(matrix.CRITERION) if suite == "criterion" else 1), "missing processes")
    print(rows, counters)


if __name__ == "__main__":
    main()
