"""Build-independent check and collection for the 32-CPU oha client comparison."""

import argparse
import gzip
import json
from pathlib import Path
import tempfile
from collections import defaultdict

import orders
import report
import run
import screen
from oha import build
from wide import plan, effects

SEEDS = (261227327, 261227328)
LABELS = ("T", "U", "T32", "U32")


def cases(seed, smoke=False):
    run.require(seed in SEEDS, "client seed")
    for block in range(1 if smoke else 8):
        for name in orders.shuffle(run.CASES, seed, block, "routes"):
            route, size, n, _ = run.CASES[name]
            lanes = 32 if name == "large" else 128
            # Each oha task claims the next request from a shared counter.
            # With 4 * lanes jobs the first tasks can exhaust the counter
            # before all lanes connect. Smoke runs only the first block.
            jobs = n if name == "large" else 32768
            for position, label in enumerate(orders.order(LABELS, seed, block, name)):
                yield dict(
                    seed=seed,
                    panel="actual32",
                    case=name,
                    block=block,
                    position=position,
                    variant=label,
                    route=route,
                    size=size,
                    lanes=lanes,
                    jobs=jobs,
                    qps=0,
                    client="oha",
                    server="tokio",
                    smoke=smoke,
                )


def identities(file):
    book = json.loads(file.read_text())
    arms = book["arms"]
    run.require(set(arms) == set(LABELS), "missing control")
    for name, arm in arms.items():
        owner = name.startswith("U")
        role = "unslow" if owner else "tokio"
        actual, n, child = arm["identity"]
        run.require(actual.startswith(role + "::") and child == str(owner).lower(), "engine")
        run.require(int(n) == (128 if name == "U" else 32), "worker count")
        run.require(arm["entry"] == build.WIDE_ATTRS[name[1:]], "entry")
        run.require(arm["main"] == arms["T" + name[1:]]["main"], "changed source")
        run.require(arm["lock"] == run.sha(build.HERE / (role + ".lock")), "lock")
        run.require(len(bytes.fromhex(arm["binary"])) == 32, "client hash")
    run.require(arms["T"]["main"] == book["original"]["src/main.rs"], "stock source")
    return {k: v["binary"] for k, v in arms.items()}


def validate(row, spec, programs):
    masks = plan.masks(row["machine"]["cores"], "client32")
    run.require(row["binaries"]["oha"] == programs[spec["variant"]], "client changed")
    run.require(len(bytes.fromhex(row["binaries"]["application"])) == 32, "server hash")
    run.validate(row, spec, masks=masks)
    run.require(row["load"]["process_ns"] >= row["load"]["elapsed_ns"], "process duration")


def collect(path, seed, smoke):
    programs = identities(build.OUT / "identity.json")
    web = run.sha(run.BIN)
    machine = plan.machine()
    masks = plan.masks(machine["cores"], "client32")

    def check():
        run.require(web == run.sha(run.BIN), "server changed")
        for variant, sha in programs.items():
            run.require(run.sha(build.OUT / ("oha-" + variant)) == sha, "client changed")

    check()
    with path.open("x") as out, tempfile.TemporaryDirectory() as temp:
        for spec in cases(seed, smoke):
            label = spec["variant"]
            if spec["position"] == 0:
                print(seed, spec["block"], spec["case"], flush=True)
            result = run.launch(
                run.BIN, build.OUT / ("oha-" + label), Path(temp), spec, masks=masks
            )
            row = dict(
                result, machine=machine, binaries={"oha": programs[label], "application": web}
            )
            out.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            out.flush()
            try:
                validate(row, spec, programs)
            except ValueError:
                print("failed validation", spec, row["web"], flush=True)
                raise
    check()


def groups(rows):
    trials = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        key = str(s["seed"]), s["case"], s["block"]
        run.require(s["variant"] not in trials[key], "duplicate")
        trials[key][s["variant"]] = r
    groups = defaultdict(list)
    for (seed, name, _), arms in sorted(trials.items()):
        for a, b in (("T", "U"), ("T32", "U32"), ("T", "T32"), ("U", "U32")):
            groups[seed, name, a, b].append((arms[a], arms[b]))
    return groups


def read(root, *, preflight=False):
    programs = identities(root / "identity.json")
    rows = []
    for seed in SEEDS[:1] if preflight else SEEDS:
        file = "actual-preflight.ndjson.gz" if preflight else f"actual-{seed}.jsonl.gz"
        with gzip.open(root / file, "rt") as f:
            for line, spec in zip(f, cases(seed, preflight), strict=True):
                row = json.loads(line)
                validate(row, spec, programs)
                if rows:
                    run.require(
                        row["binaries"]["application"] == rows[0]["binaries"]["application"]
                        and row["machine"] == rows[0]["machine"],
                        "machine or server changed",
                    )
                rows.append(row)
    return rows


def verify_preflight(root, measured):
    trials = read(root, preflight=True)
    for pilot, row in zip(trials, measured[: len(trials)], strict=True):
        run.require(pilot["spec"] == dict(row["spec"], smoke=True), "preflight plan")
        for k in ("machine", "binaries", "masks"):
            run.require(pilot[k] == row[k], "preflight changed " + k)
    return trials


def costs(row):
    # Preserve oha's own interval for the primary throughput and the screen.
    # Count process launch through exit separately, including runtime teardown.
    metrics = report.costs(row)
    load = row["load"]
    metrics["process_rate"] = 1e9 * load["jobs"] / load["process_ns"]
    metrics["outside_ms"] = (load["process_ns"] - load["elapsed_ns"]) / 1e6
    metrics["client_cores"] = metrics["load_cpu_ns"] * load["jobs"] / load["process_ns"]
    return metrics


def replay(root, check):
    rows = read(root)
    metrics = list(report.paired(rows, grouping=groups, measure=costs))
    for name, values in (
        ("pairs", metrics),
        ("screen", screen.evaluate(rows, grouping=groups)),
        ("orders", effects.sensitivity(groups(rows), measure=report.costs)),
    ):
        path = root / f"actual-{name}.csv.gz"
        body = report.table(values).encode()
        if check or path.exists():
            run.require(gzip.decompress(path.read_bytes()) == body, "actual client " + name)
        else:
            with path.open("xb") as f:
                f.write(gzip.compress(body, mtime=0))
    print(len(rows), "launches", sum(r["load"]["jobs"] for r in rows), "responses")
    report.grid(metrics, show_all=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--seed", type=int, choices=SEEDS)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.seed:
        collect(a.path, a.seed, a.smoke)
    else:
        replay(a.path, a.check)
