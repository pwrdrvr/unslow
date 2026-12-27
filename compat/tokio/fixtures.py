"""Additional unchanged macro fixtures and an on-wire Axum smoke for Linux."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile

from audit import ARMS, sha
from report import SHA, require
from stage import HERE, REV, entries, sources

LOCK = HERE / "fixtures.lock"
SSE = Path("benches/scheduler/apps/axum-sse")
MACROS = Path("tests-build")


def stage(source, folder, runtime):
    pinned = list(sources(source))
    folder.mkdir(parents=True)
    template = (source / SSE / "Cargo.toml.in").read_text()
    versions = "\n".join(line for line in template.splitlines()
                         if line.startswith(("libc =", "axum =", "tokio-stream =")))
    require(len(versions.splitlines()) == 3, "expected Axum dependency set")
    # The arm-specific packages have separate Cargo invocations. Their library
    # names remain tests_build and checked_sse in both builds.
    members = []
    for arm in ARMS:
        for kind, origin in (("macros", MACROS), ("sse", SSE)):
            name = f"fixtures-{kind}-{arm}"
            members.append(name)
            dst = folder / name
            dst.mkdir()
            for key, original in pinned:
                if Path(key).is_relative_to(origin):
                    rel = Path(key).relative_to(origin)
                    if rel.parts[0] in ("src", "tests"):
                        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(original, dst / rel)
                        require(sha(dst / rel) == sha(original), f"copy error {rel}")
            lib = "tests_build" if kind == "macros" else "checked_sse"
            settings = f"""[package]
name = "{name}"
version = "0.0.0"
edition = "2021"
publish = false

[lib]
name = "{lib}"

[dependencies]
"""
            path = json.dumps(os.path.relpath(runtime, dst))
            dependency = (f'package = "unslow", path = {path}' if arm == "owner"
                          else 'version = "=1.55.0"')
            if kind == "macros":
                # Preserve tests-build's optional dependency, including the
                # compile-fail fixture for the narrower rt configuration.
                rt = '"tokio/tokio"' if arm == "owner" else '"tokio/rt", "tokio/macros"'
                settings += f"""tokio = {{ {dependency}, optional = true }}

[features]
default = ["full"]
full = ["tokio/full"]
rt = [{rt}]

[dev-dependencies]
trybuild = "1"
"""
            else:
                settings += f'tokio = {{ {dependency}, features = ["full"] }}\n'
                if arm == "owner":
                    settings += 'upstream = { package = "tokio", version = "=1.55.0", features = ["full"] }\n'
                settings += versions + "\n"
            (dst / "Cargo.toml").write_text(settings)
    top = '[workspace]\nresolver = "2"\nmembers = ' + json.dumps(members)
    (folder / "Cargo.toml").write_text(top + "\n\n[profile.dev]\ndebug = 0\n")
    shutil.copyfile(LOCK, folder / "Cargo.lock")


def build(folder, arm):
    env = dict(os.environ)
    for key in ("CARGO_TARGET_DIR", "TRYBUILD", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)
    env.update(CARGO_INCREMENTAL="0", CARGO_TERM_COLOR="never")
    macro = f"fixtures-macros-{arm}"
    app = f"fixtures-sse-{arm}"

    def cargo(label, *args):
        log = folder / f"{arm}.{label}.log"
        with log.open("x") as output:
            status = subprocess.run(["cargo", *args, "--locked"], cwd=folder, env=env,
                                    timeout=320, stdout=output, stderr=subprocess.STDOUT)
        return status.returncode, log.read_text()

    outcome = {}
    for label, cmd in (
            ("macro", ["test", "-p", macro, "--test", "macros"]),
            ("narrow", ["test", "-p", macro, "--test", "macros",
                        "--no-default-features", "--features", "rt"]),
            ("lint", ["clippy", "-p", macro, "--test", "macros_clippy", "--no-deps"]),
            ("lint_test", ["test", "-p", macro, "--test", "macros_clippy"]),
            ("reader", ["test", "-p", app, "--bin", "driver"]),
            ("link", ["build", "--release", "-p", app, "--bins"])):
        code, log = cargo(label, *cmd)
        print(arm, label, code, flush=True)
        outcome[label] = code
        if label in ("macro", "narrow"):
            print("\n".join(s for s in log.splitlines() if s.startswith("test tests/")))
            cases = re.findall(r"^test (tests/(?:pass|fail)/[\w-]+\.rs) .*?\.\.\. (\w+)", log, re.M)
            expected = 12 if label == "macro" else 3
            require(len(cases) == len(dict(cases)) == expected, "unreported trybuild cases")
            outcome[label + "_checks"] = dict(cases)
        if label in ("reader", "lint_test") and code == 0:
            tests = re.findall(r"^test (\S+) \.\.\. ok$", log, re.M)
            require(len(tests) == (2 if label == "reader" else 1), "test count")
            outcome[label + "_checks"] = tests
        if label == "link" and code:
            raise RuntimeError(log[-900:])
    for binary in ("server", "driver"):
        target = folder / f"{arm}.{binary}"
        shutil.copy2(folder / "target" / "release" / binary, target)
        outcome[binary] = sha(target)
    return outcome


def exercise(sse, folder, arm, mode, n, count):
    """Run the unmodified clients. This is a bounded functional check."""
    header = [str(n), str(sse.LANES), str(count)]
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        trace = Path(tmp) / "groups"
        signal.alarm(30)
        try:
            with sse.child([folder / f"{arm}.server", *header, mode]) as server:
                first = server.stdout.readline().split()
                require(len(first) == 6 and first[0] == "ready" and 0 < int(first[1]) <= 65535
                        and first[2:] == header + [str(mode != "plain").lower()], "bad header")
                with sse.child([folder / "stock.driver", first[1], *header[1:], trace]) as driver:
                    require(driver.stdout.readline().strip() == "ready", "clients")
                    sse.tell(server, "start")
                    require(server.stdout.readline().strip() == "listening", "listener")
                    sse.tell(driver, "start")
                    ns, usage = driver.stdout.readline().split(maxsplit=1)
                    sse.tell(server, "done")
                    stats = server.stdout.readline()
            check = dict(elapsed=int(ns), client=json.loads(usage), server=json.loads(stats),
                         trace=sse.digest(trace))
            sse.measures(check, count, trace)
        finally:
            signal.alarm(0)
        return dict(arm=arm, mode=mode, workers=n, lanes=sse.LANES, events=count,
                    status="passed", checked=count * sse.LANES, **check,
                    groups=trace.read_bytes().hex())


def verify(result):
    """Validate every separate fixture without adding it to the test inventory."""
    require(result["source"] == REV and result["lock"] == sha(LOCK), "wrong fixture inputs")
    cases = {name.removeprefix("tests-build/") for name, _ in entries()
             if re.fullmatch(r"tests-build/tests/(?:pass|fail)/[\w-]+\.rs", name)}
    narrow_only = "tests/fail/macros_core_no_default.rs"
    groups = {"macro": cases - {narrow_only},
              "narrow": {narrow_only, "tests/pass/macros_select_cfg.rs",
                         "tests/fail/macros_select_cfg_invalid.rs"}}
    for arm in ARMS:
        row = result[arm]
        for label, names in groups.items():
            checks = row[label + "_checks"]
            require(set(checks) == names, "wrong macro cases")
            require(set(checks.values()) <= {"ok", "mismatch", "error"}, "unknown outcome")
            require((row[label] == 0) == all(s == "ok" for s in checks.values()), "status")
        require(row["reader"] == row["link"] == row["lint"] == row["lint_test"] == 0,
                "fixture build or test failed")
        require(set(row["reader_checks"]) == {"tests::arbitrary_boundaries",
                "tests::reject_wrong_missing_extra_partial_or_heartbeat_events"}, "reader")
        require(row["lint_test_checks"] == ["test_with_semicolon_without_return_type"], "lint")
        require(all(SHA.fullmatch(row[name]) for name in ("driver", "server")), "binaries")
    require(result["owner"]["server"] != result["stock"]["server"], "duplicate server")
    plan = [(a, m, n) for n in (1, 12) for m in ("plain", "heartbeat") for a in ARMS]
    for r, job in zip(result["trials"], plan, strict=True):
        require((r["arm"], r["mode"], r["workers"]) == job, "unexpected trial")
        require((r["lanes"], r["events"], r["checked"]) == (12, 4096, 49152), "event count")
        require(r["status"] == "passed" and SHA.fullmatch(r["trace"]), "incomplete trial")
        timeline = bytes.fromhex(r["groups"])
        require(hashlib.sha256(timeline).hexdigest() == r["trace"], "trace digest")
        # Initial event and one observation per group of 256 for every lane.
        shape = "<17Q"
        require(len(timeline) == 12 * struct.calcsize(shape), "trace length")
        for times in struct.iter_unpack(shape, timeline):
            require(0 < times[0] < times[1] and times[-1] <= r["elapsed"]
                    and tuple(sorted(times)) == times, "event order")
        for cost in (r["server"], r["client"]):
            require(len(cost) == 4 and all(type(x) is int and x >= 0 for x in cost)
                    and sum(cost[:2]) > 0, "process accounting")


def timeout(signum, frame):
    raise TimeoutError("timed out waiting for server or client")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path, help="the source directory within a staged parity tree")
    p.add_argument("out", type=Path)
    p.add_argument("--runtime", type=Path, default=HERE.parents[1])
    args = p.parse_args()
    if sys.platform != "linux":
        p.error("use a Linux guest")
    source, folder = args.source.resolve(), args.out.resolve()
    stage(source, folder, args.runtime.resolve())
    result = {"source": REV, "lock": sha(folder / "Cargo.lock")}
    for arm in ARMS:
        result[arm] = build(folder, arm)
    sys.path.insert(0, str(source / "benches/scheduler"))
    import sse
    signal.signal(signal.SIGALRM, timeout)
    trials = [exercise(sse, folder, a, m, w, 4096)
              for w in (1, 12) for m in sse.MODES for a in ARMS]
    result["trials"] = trials
    (folder / "fixtures.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    verify(result)
    print("checked", sum(d["checked"] for d in trials), "events in", len(trials), "trials")
    return int(any(result[a][k] for a in ARMS
                   for k in ("macro", "narrow", "lint", "lint_test", "reader")))


if __name__ == "__main__":
    sys.exit(main())
