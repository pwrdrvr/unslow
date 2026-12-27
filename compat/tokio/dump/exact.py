"""Exercise the upstream diagnostic application with real signals and the optional dump tests."""
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
import tomllib

APP = "800cea283dda123f5f43d1f5d2bb0424cfa6ad3d1d977585221f0a25d3a49527"
TEST = "23dae52fcc7480a1163ec91a2169ffc6fa9046ef31450ee10f996ff92e4492d6"


def check(ok, problem):
    if not ok:
        raise ValueError(problem)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pinned(path):
    return {(p["name"], p["version"], p["checksum"])
            for p in tomllib.loads(path.read_text())["package"] if "checksum" in p}


def compile_both(base, reference, runtime, out, arm):
    app, test = base / "examples/dump.rs", base / "tokio/tests/dump.rs"
    check((digest(app), digest(test)) == (APP, TEST), "application changed")
    out.mkdir(exist_ok=True, parents=True)
    dep = 'version = "=1.55.0"' if arm == "stock" else 'package = "unslow", path = ' + json.dumps(os.path.relpath(runtime, out))
    (out / "Cargo.toml").write_text(f"""[package]
name = "dump-check-{arm}"
version = "0.0.0"
publish = false
edition = "2021"

[workspace]

[features]
default = ["taskdump"]
taskdump = ["tokio/taskdump"]

[dependencies]
tokio = {{ {dep}, features = ["full"] }}

[[bin]]
name = "dump"
path = {json.dumps(os.path.relpath(app, out))}

[[test]]
name = "dump"
path = {json.dumps(os.path.relpath(test, out))}
""")
    (out / "Cargo.lock").write_bytes(reference.read_bytes())
    env = dict(os.environ, RUSTFLAGS="--cfg tokio_unstable", CARGO_TARGET_DIR=str(out / "target"))
    env.pop("CARGO_ENCODED_RUSTFLAGS", None)

    def cargo(*args):
        return subprocess.run(["cargo", *args], text=True, check=True, cwd=out, timeout=160,
                              capture_output=False, stdout=subprocess.PIPE, env=env).stdout.splitlines()

    cargo("check", "--offline", "--quiet", "--all-targets")
    check(pinned(out / "Cargo.lock") <= pinned(reference), "lock drift")
    items = [json.loads(line) for line in
             cargo("test", "--no-run", "--message-format=json", "--frozen", "--quiet", "--test", "dump")]
    test_bin, = [Path(m["executable"]) for m in items
                 if m["reason"] == "compiler-artifact" and m["target"]["kind"] == ["test"]]
    app_bin = out / "target/debug/dump"
    if not app_bin.exists():
        cargo("build", "--frozen", "--quiet", "--bin", "dump")
    return app_bin, test_bin


def signals(binary, log):
    out = bytearray()
    process = subprocess.Popen([binary], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL)
    def until(needle, count):
        limit = time.monotonic() + 6
        while out.count(needle) < count:
            check(time.monotonic() < limit, f"no response to signal, last bytes {out[-240:]!r}")
            if select.select([process.stdout], [], [], .25)[0]:
                data = os.read(process.stdout.fileno(), 65536)
                check(data, f"unexpected exit {process.poll()}")
                out.extend(data)
    try:
        until(b"twice within 1 second to exit", 1)
        # Give the two tasks a chance to reach the barrier before sampling.
        time.sleep(.2)
        process.send_signal(signal.SIGINT)
        until(b"twice within 1 second to exit", 2)
        process.send_signal(signal.SIGINT)
        try:
            tail, _ = process.communicate(timeout=.7)
        except subprocess.TimeoutExpired:
            # The first trace can take more than a second to symbolize.
            process.send_signal(signal.SIGINT)
            tail, _ = process.communicate(timeout=3)
        out.extend(tail)
        check(process.returncode == 0, f"child status {process.returncode}")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        log.write_bytes(out)
    parts = bytes(out).split(b"-"*80)
    check(len(parts) >= 3, "application did not print a dump")
    chunks = re.split(br"TASK ([^:\n]+):\n", parts[1])
    ids, traces = chunks[1::2], chunks[2::2]
    check(len(ids) == len(set(ids)), "repeated task ID")
    frames = []
    for stack in traces:
        # Ignore the submission-site fallback. Count only observed stack names.
        # Restrict the application symbols to actual call frames. A
        # generic wrapper can also contain the name of the future type.
        lines = [line for line in stack.splitlines() if b" spawned at " not in line]
        body = b"\n".join(line for line in lines if b"<unslow::" not in line)
        frames.append([bool(re.search(br"\bdump::main::(?:\{[^\n:]*\}::)?" + c + br"\b", body))
                       for c in (b"a", b"b", b"c")] + [b"Barrier" in body or b"barrier" in body])
    return dict(tasks=len(ids), frames=frames, exit=process.returncode)


def invoke(binary, log):
    suite = subprocess.check_output([binary, "--list"], text=True, timeout=5)
    for line in suite.splitlines():
        if not line.endswith(": test"):
            continue
        case = line[:-6]
        args = [binary, "--exact", case, "--nocapture", "--test-threads=1"]
        try:
            res = subprocess.run(args, timeout=20, capture_output=True, text=True)
            output = res.stdout + res.stderr
            status = "passed" if res.returncode == 0 and "1 passed" in output else "failed"
            if status != "passed":
                print(case, output[-390:], flush=True)
        except subprocess.TimeoutExpired as e:
            status = "timeout"
            output = (e.stdout or b"").decode() + (e.stderr or b"").decode()
        (log / (case + ".log")).write_text(output)
        yield case, status


def run(source, reference, runtime, folder, arms, repeats):
    check(repeats > 0, "positive sample count required")
    check(arms and len(set(arms)) == len(arms) and set(arms) <= {"stock", "unslow"},
          "expected stock,unslow")
    check(all(not (folder / arm).exists() for arm in arms), "use a fresh build directory")
    for arm in arms:
        out = folder / arm
        app, tests = compile_both(source, reference, runtime, out, arm)
        runs = [signals(app, out / f"signal-{i}.log") for i in range(repeats)]
        print(arm, runs[:2], len(runs), flush=True)
        outcomes = dict(invoke(tests, out))
        report = dict(program=arm, app_sha256=APP, tests_sha256=TEST,
                      app_link=digest(app), tests_link=digest(tests), runs=runs, outcomes=outcomes)
        (folder / f"{arm}.json").write_text(json.dumps(report, sort_keys=True) + "\n")
        print(arm, outcomes, flush=True)


if __name__ == "__main__":
    run(*(Path(arg).resolve() for arg in sys.argv[1:5]), sys.argv[5].split(","), int(sys.argv[6]))
