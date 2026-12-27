"""Build one connection check under two aliases. Use bounded.py for Linux measurements."""
import argparse
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

HERE = Path(__file__).resolve().parent
ARMS = ("tokio", "unslow")
MODES = ("yield", "notify", "accept", "connect")
FEATURES = ["rt-multi-thread", "macros", "net", "sync", "time"]


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def packages(path):
    return {(p["name"], p["version"], p["checksum"])
            for p in tomllib.loads(path.read_text())["package"] if "checksum" in p}


def source_id(body, usage):
    return sha256(body.read_bytes() + usage.read_bytes()).hexdigest()


def build(runtime, out, app=HERE / "accept.rs", *, label_owner=False):
    out.mkdir(parents=True, exist_ok=False)
    binaries = {}
    bodies = set()
    for role in ARMS:
        root = out / role
        (root / "src").mkdir(parents=True)
        shutil.copyfile(app, root / "src/main.rs")
        shutil.copyfile(runtime / "examples/shared/usage.rs", root / "src/usage.rs")
        bodies.add(source_id(root / "src/main.rs", root / "src/usage.rs"))
        dep = ('version = "=1.55.0"' if role == "tokio" else
               'package = "unslow", path = ' + json.dumps(os.path.relpath(runtime, root)))
        extra = ""
        if label_owner:
            default = ["owner"] if role == "unslow" else []
            extra = f"[features]\ndefault = {json.dumps(default)}\nowner = []\n\n"
        (root / "Cargo.toml").write_text(f"""[package]
name = "accept"
version = "0.0.0"
edition = "2024"
publish = false

{extra}[dependencies]
tokio = {{ {dep}, default-features = false, features = {json.dumps(FEATURES)} }}
libc = "0.2"

[workspace]
""")
        shutil.copyfile(runtime / "Cargo.lock", root / "Cargo.lock")
        env = dict(os.environ, CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(out / "target"))
        for key in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
            env.pop(key, None)

        def cargo(*args):
            subprocess.run(["cargo", *args], cwd=root, env=env, timeout=150, check=True)

        cargo("check", "--offline", "--quiet")
        require(packages(root / "Cargo.lock") <= packages(runtime / "Cargo.lock"), "lock drift")
        cargo("clippy", "--frozen", "--no-deps", "--", "-D", "warnings")
        cargo("build", "--frozen", "--release")
        binary = root / "accept"
        shutil.copy2(out / "target/release/accept", binary)
        binaries[role] = sha256(binary.read_bytes()).hexdigest()
    require(len(set(binaries.values())) == 2 and len(bodies) == 1, "same binary or different source")
    meta = dict(engine=binaries, source=bodies.pop())
    (out / "build.json").write_text(json.dumps(meta, sort_keys=True) + "\n")


def ticks():
    with open("/proc/stat") as f:
        vals = list(map(int, f.readline().split()[1:9]))
    return vals[7], sum(vals)


def schedule(reps):
    """Use all 24 permutations and both engine positions in each set of 24 blocks."""
    orders = [MODES[:1] + rem for rem in itertools.permutations(MODES[1:])]
    for rep in range(reps):
        base, rotation = divmod((rep * 7) % 24, 4)
        fixed = orders[base]
        order = fixed[rotation:] + fixed[:rotation]
        parity = sum(x > y for i, x in enumerate(order) for y in order[i+1:]) % 2
        for held in ((0, 3) if base % 2 == 0 else (3, 0)):
            for mode in order:
                engines = ARMS if (parity + held) % 2 == 0 else ARMS[::-1]
                for pos, engine in enumerate(engines):
                    yield rep, held, mode, pos, engine


def time_wait():
    for line in Path("/proc/net/sockstat").read_text().splitlines():
        parts = line.split()
        if parts[0] == "TCP:":
            return int(parts[1 + parts.index("tw")])
    raise ValueError("no TCP totals")


def pilot_source():
    """Reconstruct the exact original binding code for the separate controls."""
    body = (HERE / "accept.rs").read_text()
    start = body.index("    let ordinal: u16")
    end = body.index("    let mut results", start)
    body = body[:start] + body[end:]
    return (body.replace(", bind: &str", "").replace(", bind: String", "")
            .replace(", &bind)", ")").replace(", bind)", ")")
            .replace("TcpListener::bind(bind)", 'TcpListener::bind("127.0.0.1:0")'))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    build(args.runtime.resolve(), args.out.resolve())
