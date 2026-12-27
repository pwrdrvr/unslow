"""Check fixed work and compare each CPU architecture and affinity separately."""
import argparse
from collections import Counter, defaultdict
from contextlib import redirect_stdout
import csv
from io import StringIO
from itertools import product
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
for sub in ("scripts", "experiments/admission", "experiments/peers"):
    sys.path.insert(0, str(HERE.parents[1] / sub))

import bench
from bench import require
import cases
import exchanges
import pairs
import recovery
import results
import lab
import intervals
import waves

HOSTS = {"intel": ("x86_64", 32), "arm": ("aarch64", 16), "amd": ("x86_64", 16)}
PUBLISHED = ["intel", "arm", "amd"]
EXTRA = {host: ("waves", "intervals") for host in ("arm", "amd")}
RELEASES = ["7f43ac7b6494731d02f3188e42fee92e90880fa7",
            "0d2741400cc1c0da557cff2ebde2a12e4c2c1458",
            "bf21eb79e9729d6decc4035cd8683afb93454c68"]
PEERS = ("base", "off", "on")
KEYS = ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns")
COMPARE = (("tokio", "unslow1"), ("tokio", "unslow4"), ("unslow1", "unslow4"))


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def topology(host, folder):
    arch, count = HOSTS[host]
    lines = (folder / "machine.txt").read_text().splitlines()
    require(lines[:3] == RELEASES, "runner or runtime revision")
    require(f"host: {arch}-unknown-linux-gnu" in lines, "wrong architecture")
    cores = {}
    for line in lines:
        if re.fullmatch(r"\d+,\d+,\d+,[\d-]*", line):
            cpu, core, socket, _ = line.split(",")
            require(cpu not in cores, "duplicate CPU")
            cores[cpu] = (core, socket)
    require(len(cores) == count and len(set(cores.values())) == 16, "unexpected CPU layout")
    first = {}
    for cpu, core in cores.items():
        first.setdefault(core, cpu)
    masks = (folder / "affinity.txt").read_text().splitlines()
    for n, row in zip(results.BUDGETS, masks, strict=True):
        k, cpus = row.split()
        require(int(k) == n and cpus.split(",") == list(first.values())[:n],
                "not the first hardware thread on each of the first n distinct cores")
    hashes = []
    for name in ("machine", "native", "before", "peers", "requests"):
        for line in (folder / (name + ".txt")).read_text().splitlines():
            if re.match(r"^[a-f0-9]{64}  target/", line):
                hashes.append(line.split()[0])
    require(len(hashes) == len(set(hashes)) == 10, "binary fingerprints")
    suites = (folder / "tests.txt").read_text().splitlines()
    require(all(x.startswith("test result: ok.") and " 0 failed;" in x for x in suites),
            "release tests")
    require(len(suites) == 24 and sum(int(x.split()[3]) for x in suites) == 146, "partial tests")
    return lines[3].split()[1]


def controls_identity(folder, study, groups):
    masks = dict(line.split() for line in (folder / "affinity.txt").read_text().splitlines())
    for cell, records in groups.items():
        require(all(r["mask"] == masks[str(cell[0])] for r in records),
                "control placement differs from the main comparison")
    files = (folder / (study + ".txt")).read_text().splitlines()
    fingerprints = [line.split()[0] for line in files]
    count = 2 if study == "waves" else 1
    require(len(files) == len(set(fingerprints)) == count and
            all(re.fullmatch(r"[a-f0-9]{64}  target/[^ ]+", line) for line in files),
            "control binaries")
    if study == "waves":
        original, = (line.split()[0] for line in (folder / "machine.txt").read_text().splitlines()
                     if line.endswith("  target/platform/bin/compare"))
        require(fingerprints[0] == original, "different default executable in width control")


def controls(folder):
    rescue = read(folder / "rescue.csv")
    for row, (n, arm) in zip(rescue, product((1, 2, 4, 8), bench.ENGINES), strict=True):
        require((int(row["budget"]), row["engine"]) == (n, arm), "rescue order")
        require(int(row["workers"]) == n*(4 if arm == "unslow4" else 1), "rescue workers")
        require(int(row["rounds"]) == 100 and int(row["fuse_ms"]) == 20, "rescue work")
        require(0 <= int(row["before_fuse"]) <= int(row["different_worker"]) <= 100,
                "impossible rescue")
        ns = [int(row[k]) for k in ("p50_ns", "p95_ns", "p99_ns", "max_ns")]
        require(0 < ns[0] and ns == sorted(ns), "rescue times")
    calibrate = read(folder / "calibrate.csv")
    expected = ["control", "os_yield", "tokio_yield", "unslow1_yield", "unslow4_yield",
                "tokio_idle_8", "unslow1_idle_8", "unslow4_idle_8"]
    for r, name in zip(calibrate, expected, strict=True):
        require(r["case"] == name and int(r["iterations"]) == (0 if "idle" in name else 200000),
                "wrong calibration")
        check_usage(r)
    return rescue


def check_usage(row):
    require(int(row["switches"]) == int(row["voluntary"]) + int(row["involuntary"]),
            "incorrect switch total")
    require(min(int(row[k]) for k in ("user_us", "sys_us", "voluntary", "involuntary")) >= 0,
            "negative usage")


def matrix(folder, mode):
    data = []
    groups = [("all", results.BUDGETS)] if mode == "open" else [
        (f"pinned-{n}", (n,)) for n in results.BUDGETS]
    for name, widths in groups:
        rows = read(folder / f"{name}.csv")
        bench.validate_matrix(rows, repeat=6, cpus=widths, profiles=bench.PROFILES, scale=1)
        expected = ((t, p, str(n), a) for t in range(6) for p in bench.PROFILES
                    for n in widths for a in bench.engine_order(t))
        for row, want in zip(rows, expected, strict=True):
            check_usage(row)
            require(int(row["host_ticks"]) > 0, "empty CPU snapshot")
            require((int(row["trial"])-1, row["profile"], row["budget"], row["engine"]) == want,
                    "unexpected process order")
        data.extend(rows)
    results.check(data)
    return data


def ratios(a, b):
    return {k+"_ratio": float(b[k])/float(a[k]) for k in KEYS}


def classify(a, b):
    return results.classify(ratios(a, b))


def omit(rows, trial):
    return {k: median(float(row[k]) for row in rows if int(row["trial"]) != trial) for k in KEYS}


def comparisons(rows):
    cells = defaultdict(list)
    for row in rows:
        cells[row["profile"], int(row["budget"]), row["engine"]].append(row)
    mids = results.medians(rows)
    for case, n, (base, after) in product(bench.PROFILES, results.BUDGETS, COMPARE):
        i, j = (case, n, base), (case, n, after)
        a, b = mids[i], mids[j]
        before, candidate = cells[i], cells[j]
        ratios6 = [ratios(x, y) for x, y in zip(before, candidate, strict=True)]
        status = classify(a, b)
        outcome = dict(case=case, cpus=n, reference=base, engine=after,
                       verdict=status, favorable_cpu_rate=int(
                           b["cpu_ns_job"] < a["cpu_ns_job"] and b["jobs_sec"] > a["jobs_sec"]),
                       repeats=sum(results.classify(r) == status for r in ratios6),
                       omissions=sum(classify(omit(before, t), omit(candidate, t)) == status
                                     for t in range(1, 7)))
        for k, v in ratios(a, b).items():
            samples = [x[k] for x in ratios6]
            outcome[k] = round(v, 6)
            outcome[k+"_paired_median"] = round(median(samples), 6)
            outcome[k+"_min"] = round(min(samples), 6)
            outcome[k+"_max"] = round(max(samples), 6)
        for arm, data in (("before", a), ("after", b)):
            for name in (*KEYS, "cores", "user_ns_job", "sys_ns_job", "switches", "moves",
                         "delay_moves", "overload_moves", "stall_moves", "parks"):
                outcome[arm+"_"+name] = data[name]
        yield outcome


def injection(rows):
    """Lower bounds using the exact integer rank from examples/compare.rs.

    Only one client runs and a wave must finish before the next can start.
    There is one poll per child, with no timer or independent background job.
    """
    for r in rows:
        if r["profile"] != "inject" or r["engine"] == "tokio":
            continue
        jobs, width = int(r["jobs"]), int(r["width"])
        require(r["clients"] == "1" and jobs == int(r["polls"]) == int(r["cross_edges"])
                and not int(r["resume_changes"]) and not jobs % width, "injection shape")
        batches, moves = int(r["batches"]), int(r["moves"])
        require(0 <= batches and 0 <= moves <= jobs, "impossible movement count")
        lower_ns = last_ns = 0
        for field, permille in (("p50_ns", 500), ("p95_ns", 950), ("p99_ns", 990),
                                ("p999_ns", 999), ("max_ns", 1000)):
            # Every rank at and above this one meets the threshold, including ties.
            count = jobs - (permille * jobs + 999) // 1000 + 1
            waves = (count + width - 1) // width
            ns = int(r[field])
            # A child's observed latency fits inside its own wave. Count only
            # the increment above earlier thresholds to avoid double counting.
            lower_ns += (ns - last_ns) * waves
            last_ns = ns
            require(lower_ns <= int(r["wall_ns"]), "wave spans exceed the timed window")
            if permille == 500:
                affected = waves
                original = max(0, count - moves)
                no_export = max(0, count - width * batches)
        yield dict(engine=r["engine"], cpus=r["budget"], trial=r["trial"],
                   p50_ns=r["p50_ns"], min_waves_at_p50=affected,
                   min_original_at_p50=original, min_no_export_at_p50=max(0, affected - batches),
                   min_jobs_without_export_at_p50=no_export,
                   min_wave_wall_pct=round(100 * lower_ns / int(r["wall_ns"]), 3),
                   moves=moves, batches=batches, residual=moves - 16*batches,
                   handoffs=r["handoffs"], steal_ticks=r["steal_ticks"])


def assembly(folder):
    columns = ["instructions", "lock", "mem_xchg", "lse", "exclusive", "outlined_atomics",
               "outlined_other_refs", "clock_calls", "clock_other_refs", "div"]
    builds = {}
    for name in ("previous", "generic", "native"):
        rows = read(folder / (name+".csv"))
        require(rows and all(int(r["instructions"]) > 0 for r in rows), "empty static body")
        builds[name] = {r["symbol"]: r for r in rows}
        require(len(builds[name]) == len(rows), "multiple bodies for one symbol")
    common = set(builds["generic"]) & set(builds["native"])
    require(len(common) >= 5, "too few matched symbols")
    for name, table in builds.items():
        symbols = list(table) if name == "previous" else common
        counts = {k: sum(int(table[s][k]) for s in symbols) for k in columns}
        yield dict(build=name, used=len(symbols), observed=len(table), **counts)


def supplemental(folder):
    delta = list(recovery.root(read(folder/"changes.csv")))
    require(len(delta) == 42, "revision grid")
    req = read(folder/"requests.csv")
    checksums = {}
    for row, expected in zip(req, cases.plan(4), strict=True):
        cases.validate(row, expected, checksums)
    require(len(req) == 414, "request grid")
    with redirect_stdout(StringIO()) as out:
        pairs.report(folder/"peers.csv", PEERS, exchanges.CELLS)
    summary = list(csv.DictReader(StringIO(out.getvalue())))
    peer_rows = [r for r in read(folder/"peers.csv") if r["lane"] == "0"]
    require(len(peer_rows) == 162, "conversation grid")
    for r in peer_rows:
        require(0 <= int(r["home"]) <= int(r["moves"]), "bad rejoin count")
        require(r["arm"] == "on" or r["home"] == "0", "recovery when disabled")
    return summary


def table(rows):
    rows = list(rows)
    w = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


def lab_results(folder):
    path = folder / "revisions.jsonl"
    lab.read(path)
    with path.open() as f:
        meta = json.loads(next(f))
        mask = (folder / "affinity.txt").read_text().splitlines()[1].split()[1]
        require(meta["host"]["affinity"] == list(map(int, mask.split(","))), "lab placement")
        require(meta["host"]["arch"] == "x86_64" and meta["host"]["model"] == "AMD EPYC 9R14",
                "lab processor")
        # Hash the recorded path-to-digest lists. Each entry was checked against
        # the corresponding Git blob in d5813d4 or bf21eb7 before publication.
        sources = {
            "base": "32aa632755342bb9a63479daf53581eeb3afebc36a469efe1e37f41a214f76e5",
            "after": "071d907dfebb47397897e6a262d6308dc2323eaf6be76ea020d45854903500ae",
        }
        for arm, expected in sources.items():
            build = meta["builds"][arm]
            require(build["revision_at_build"] == RELEASES[0], "lab runner")
            sources_json = json.dumps(build["source"], sort_keys=True, separators=(",", ":"))
            require(sha256(sources_json.encode()).hexdigest() == expected, "lab source hashes")
        for raw in f:
            for bundle in json.loads(raw)["bundles"]:
                window = bundle["machine_cpu"]
                require(0 <= window["steal"] <= window["ticks"] and window["ticks"] > 0,
                        "lab CPU ticks")


def analyze(folder, host, view):
    version = topology(host, folder)
    controls(folder)
    peers = supplemental(folder)
    for study in EXTRA.get(host, ()):
        module = {"waves": waves, "intervals": intervals}[study]
        controls_identity(folder, study, module.read(folder / (study + ".csv")))
    if host == "amd":
        lab_results(folder)
    code = list(assembly(folder))
    if view in ("asm", "peers"):
        for row in (code if view == "asm" else peers):
            yield dict(host=host, **row)
    for mode in ("open", "pinned"):
        rows = matrix(folder, mode)
        pairs_data = list(comparisons(rows))
        bounds = list(injection(rows))
        if view == "injection":
            for row in bounds:
                yield dict(host=host, placement=mode, **row)
        if view == "details":
            for x in pairs_data:
                yield dict(host=host, placement=mode, **x)
        if view == "summary":
            for ref, engine in COMPARE:
                group = [x for x in pairs_data if (x["reference"], x["engine"]) == (ref, engine)]
                stats = Counter(x["verdict"] for x in group)
                yield dict(host=host, rustc=version, placement=mode, reference=ref, engine=engine,
                           favorable=sum(x["favorable_cpu_rate"] for x in group),
                           win=stats["win"], other=stats["other"], loss=stats["loss"],
                           stable_wins=sum(x["verdict"] == "win" and x["omissions"] == 6 for x in group),
                           unanimous=sum(x["verdict"] == "win" and x["repeats"] == 6 for x in group),
                           host_ticks=sum(int(x["host_ticks"]) for x in rows),
                           steal_ticks=sum(int(x["steal_ticks"]) for x in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("view", nargs="?", choices=["summary", "details", "asm", "peers", "injection"],
                        default="summary")
    parser.add_argument("--hosts", choices=HOSTS, nargs="+", default=PUBLISHED)
    args = parser.parse_args()
    table(row for host in args.hosts for row in analyze(HERE/"results"/host, host, args.view))
