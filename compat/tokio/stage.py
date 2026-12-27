"""Build two Cargo clients of the same verified, read-only source tree."""
from __future__ import annotations

import argparse
import hashlib
import os
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
REV = "50f229db936b630c423c5fb2b7facf7d5772fe31"
PIN = HERE / "sources.sha256"
LOCK = HERE / "Cargo.lock"
WORKSPACE = """[workspace]
resolver = "2"
members = ["stock", "owner", "stock-tests", "owner-tests", "stock-apps", "owner-apps"]

[profile.dev]
debug = 0
incremental = false

[profile.release]
codegen-units = 1
"""
COMMON = """
[features]
default = ["full", "test-util"]
full = ["fs", "io-util", "io-std", "macros", "net", "process", "rt", "rt-multi-thread", "signal", "sync", "time"]
fs = []
io-util = []
io-std = []
macros = []
net = []
process = []
rt = []
rt-multi-thread = ["rt"]
signal = []
sync = []
time = []
test-util = []

[lints.rust]
unexpected_cfgs = "allow"

[dependencies]
libc = "0.2"
tokio-stream = "=0.1.19"
tokio-util = { version = "0.7", features = ["full"] }
"""
BENCH = """
criterion = "0.5.1"
rand = "0.9"
rand_chacha = "0.9"
"""
TESTS = """
tokio-test = "0.4"
bytes = "1"
mio = { version = "1", features = ["net", "os-poll", "os-ext"] }
futures = { version = "0.3", features = ["async-await"] }
futures-test = "0.3.31"
mockall = "0.13"
async-stream = "0.3"
futures-concurrency = "7.6.3"
socket2 = { version = "0.6", features = ["all"] }
proptest = "1"
tempfile = "3.1.0"
rand = "0.10.3"
nix = { version = "0.32.0", default-features = false, features = ["fs", "socket"] }
pin-project-lite = "0.2"
backtrace = "0.3.58"
"""
APPS = """
tokio-test = "0.4"
rand = "0.9"
tracing = "0.1"
tracing-subscriber = { version = "0.3", features = ["env-filter"] }
bytes = "1"
futures = { version = "0.3", features = ["thread-pool"] }
http = "1"
serde = "1"
serde_derive = "1"
serde_json = "1"
httparse = "1"
httpdate = "1"
once_cell = "1"
"""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entries():
    seen = set()
    for line in PIN.read_text().splitlines():
        checksum, name = line.split("  ", 1)
        if name in seen or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError(f"bad manifest entry {name}")
        seen.add(name)
        yield name, checksum


def sources(source):
    """Resolve only versioned relative paths and reject modified inputs."""
    for name, checksum in entries():
        path = source / name
        if not path.resolve().is_relative_to(source.resolve()) or sha(path) != checksum:
            raise ValueError(f"expected {REV} for {name}")
        yield name, path


def export_git(repo, output):
    """Use the object database, never checkout or clean a caller's branch."""
    with subprocess.Popen(
        ["git", "-C", repo, "--no-replace-objects", "cat-file", "--batch"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as git:
        for name, checksum in entries():
            git.stdin.write(f"{REV}:{name}\n".encode())
            git.stdin.flush()
            head = git.stdout.readline().split()
            if len(head) != 3 or head[1] != b"blob":
                raise ValueError(f"missing {REV}:{name}")
            data = git.stdout.read(int(head[2]))
            if git.stdout.read(1) != b"\n" or hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError(f"corrupt object {name}")
            dest = output / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(data)
        git.stdin.close()
        if git.wait():
            raise ValueError("git cat-file failed")


def targets(folder):
    return sorted(folder.glob("*.rs"))


def package(tree, runtime, arm, group):
    members = []
    name = arm + group
    directory = tree / name
    directory.mkdir()
    manifest = f"""[package]
name = "parity-{name}"
version = "0.0.0"
edition = "2021"
publish = false
autobins = false
autobenches = false
autoexamples = false
autotests = false
""" + COMMON
    # The direct dependency is named tokio in both builds. The renamed copy
    # only unifies the I/O and test feature set in the transitive graph.
    key = "tokio" if arm == "stock" else "upstream"
    flags = '"full", "test-util"' if group == "-tests" else '"full"'
    manifest += f'{key} = {{ package = "tokio", version = "=1.55.0", features = [{flags}] }}\n'
    if arm == "owner":
        rel = json.dumps(os.path.relpath(runtime, directory))
        manifest += f'tokio = {{ package = "unslow", path = {rel}, features = [{flags}] }}\n'
    manifest += {"": BENCH, "-tests": TESTS, "-apps": APPS}[group]
    if group == "-apps":
        manifest += f"""
[target.'cfg(all(tokio_unstable, target_os = "linux"))'.dependencies]
{key} = {{ package = "tokio", version = "=1.55.0", features = ["tracing", "taskdump"] }}
"""
    root = tree / "source"
    if group == "-tests":
        specs = [("test", targets(root / "tokio/tests"))]
    elif group == "-apps":
        specs = [
            ("example", targets(root / "examples") + targets(root / "stress-test/examples")),
            ("bin", targets(root / "tests-integration/src/bin")),
            ("test", targets(root / "tests-integration/tests")),
        ]
    else:
        specs = [
            ("example", targets(root / "benches/examples")),
            ("bench", targets(root / "benches")),
        ]
    for kind, paths in specs:
        for path in paths:
            rel = json.dumps(os.path.relpath(path, directory))
            manifest += f'\n[[{kind}]]\nname = "{path.stem}"\npath = {rel}\n'
            if kind == "bench":
                manifest += "harness = false\n"
            members.append((kind, path.relative_to(root).as_posix()))
    if name == "owner":
        # Independent placement controls, never part of the imported scores.
        shutil.copyfile(HERE / "identity.rs", directory / "identity.rs")
        manifest += '\n[[test]]\nname = "unslow_identity"\npath = "identity.rs"\n'
    (directory / "Cargo.toml").write_text(manifest)
    return members


def stage(source, tree, runtime):
    sources_list = list(sources(source))
    if not (runtime / "src/lib.rs").is_file():
        raise ValueError("expected the Unslow crate root")
    tree.mkdir(parents=True, exist_ok=False)
    for name, path in sources_list:
        dest = tree / "source" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    list(sources(tree / "source"))
    (tree / "Cargo.toml").write_text(WORKSPACE)
    if LOCK.exists():
        shutil.copyfile(LOCK, tree / LOCK.name)
    counts = {}
    for group in ("", "-tests", "-apps"):
        base = package(tree, runtime, "stock", group)
        candidate = package(tree, runtime, "owner", group)
        if base != candidate:
            raise ValueError("client source sets differ")
        for kind, _ in base:
            key = ("benchmarks" + group) + "/" + kind
            counts[key] = counts.get(key, 0) + 1
    print(f"Verified {len(sources_list)} inputs at {REV}. Each dependency gets {counts}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--runtime", type=Path, default=HERE.parents[1])
    p.add_argument("--git", action="store_true", help="read pinned Git blobs, ignoring working edits")
    args = p.parse_args()
    if args.git:
        args.output.resolve().parent.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as tmp:
            export_git(args.source.resolve(), Path(tmp))
            stage(Path(tmp), args.output.resolve(), args.runtime.resolve())
    else:
        stage(args.source.resolve(), args.output.resolve(), args.runtime.resolve())
