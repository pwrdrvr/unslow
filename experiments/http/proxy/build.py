"""Compile Pingora twice. Change the runtime dependency, leave its Rust source untouched."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tomllib

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "target/proxy"
PACKAGE = "pingora-runtime-0.9.1"
DIGEST = "09d2c5be0a8fcffa36c23d21b3d6ec5bad113395086f5b4e1a0c50b300c674c0"


def require(check, msg):
    if not check:
        raise ValueError(msg)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def graph(path):
    return [
        pkg
        for pkg in tomllib.loads(path.read_text())["package"]
        if pkg["name"] not in ("unslow", "unslow-proxy", "pingora-runtime")
    ]


def build(crate, bootstrap):
    require(sha(crate) == DIGEST, "unexpected pingora-runtime crate")
    OUT.mkdir(parents=True, exist_ok=True)
    for name in ("T", "U"):
        arm = OUT / name
        runtime = arm / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        with tarfile.open(crate, "r:gz") as package:
            for member in package:
                rel = Path(member.name).relative_to(PACKAGE)
                if not (str(rel) == "Cargo.toml" or rel.parts[0] == "src"):
                    continue
                require(
                    member.isfile() and ".." not in rel.parts and not rel.is_absolute(), member.name
                )
                path = runtime / rel
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(package.extractfile(member).read())
        print("runtime", name, sha(runtime / "src/lib.rs"), flush=True)
        dep = 'version = "=1.55.0"'
        if name == "U":
            original = runtime / "Cargo.toml"
            text = original.read_text()
            dep = 'path = "../../../../..", package = "unslow"'
            for kind in ("dependencies", "dev-dependencies"):
                key = f'[{kind}.tokio]\nversion = "1"'
                require(text.count(key) == 1, "runtime dependency")
                text = text.replace(
                    key, f'[{kind}.tokio]\npath = "../../../../../.."\npackage = "unslow"'
                )
            original.write_text(text)
        (arm / "Cargo.toml").write_text(f"""[workspace]

[package]
name = "unslow-proxy"
edition = "2024"
version = "0.1.0"
publish = false

[[bin]]
name = "proxy"
path = "../../../proxy/main.rs"

[features]
owner = []

[dependencies]
tokio = {{ {dep}, features = ["full"] }}
libc = "0.2"
async-trait = "0.1"
pingora-core = "=0.9.1"
pingora-proxy = "=0.9.1"

[patch.crates-io]
pingora-runtime = {{ path = "runtime" }}
""")
        env = {**os.environ, "CARGO_TARGET_DIR": str(OUT / "deps")}
        lock = arm / "Cargo.lock"
        if bootstrap:
            if name == "U":
                shutil.copyfile(OUT / "T/Cargo.lock", lock)
            subprocess.run(["cargo", "tree", "--depth", "0"], check=True, cwd=arm, env=env)
        else:
            shutil.copyfile(HERE / (name + ".lock"), lock)
        require(graph(lock) == graph(OUT / "T/Cargo.lock"), "transitive dependencies changed")
        cmd = ["cargo", "build", "--release", "--locked", "--bin", "proxy"]
        if name == "U":
            cmd += ["--features", "owner"]
        subprocess.run(cmd, check=True, cwd=arm, env=env)
        dest = OUT / ("proxy-" + name)
        shutil.copy2(OUT / "deps/release/proxy", dest)
        print(name, "locked", sha(lock), "binary", sha(dest), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("crate", type=Path)
    p.add_argument("--bootstrap", action="store_true")
    args = p.parse_args()
    build(args.crate, args.bootstrap)
