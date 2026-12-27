"""Rebuild the real oha HTTP client with just the direct Tokio dependency selected here."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "target/oha-src"
OUT = ROOT.parent / "clients"
PACKAGE = "oha-1.5.0"
DIGEST = "1fddd4effbd6f9a2818ab1682c90a1653624958ab463b088cc591ee075a62b6c"
ENTRY = "#[tokio::main]"
ATTRS = {
    "": ENTRY,
    "3": "#[tokio::main(worker_threads = 3)]",
    "1": '#[tokio::main(flavor = "current_thread")]',
}
VARIANTS = ("T", "T3", "T1", "U", "U3", "U1")
WIDE_ATTRS = {"": ENTRY, "32": "#[tokio::main(worker_threads = 32)]"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(value, reason):
    if not value:
        raise ValueError(reason)


def stage(path):
    require(sha(path) == DIGEST, "expected published oha 1.5.0 crate")
    ROOT.mkdir(parents=True, exist_ok=False)
    OUT.mkdir(exist_ok=False)
    with tarfile.open(path, "r:gz") as src:
        for entry in src:
            rel = Path(entry.name).relative_to(PACKAGE)
            if rel.parts[0] != "src" and str(rel) not in (
                "Cargo.toml.orig",
                "Cargo.lock",
                "LICENSE",
                ".cargo_vcs_info.json",
                "README.md",
            ):
                continue
            require(".." not in rel.parts and not rel.is_absolute() and entry.isfile(), entry.name)
            dest = ROOT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.extractfile(entry).read())
    (ROOT / "Cargo.lock").rename(ROOT / "original.lock")
    return {str(p.relative_to(ROOT)): sha(p) for p in sorted((ROOT / "src").glob("**/*.rs"))}


def manifest(owner):
    original = (ROOT / "Cargo.toml.orig").read_text()
    line = 'tokio = { version = "1.38.1", features = ["full"] }'
    require(original.count(line) == 1, "unexpected dependency")
    dep = 'package = "unslow", path = "../../../.."' if owner else 'version = "=1.55.0"'
    return (
        original.replace(line, "tokio = { " + dep + ', features = ["full"] }') + "\n[workspace]\n"
    )


def graph(path):
    data = tomllib.loads(path.read_text())
    return [p for p in data["package"] if p["name"] not in ("oha", "unslow")]


def cargo(*args):
    subprocess.run(
        ["cargo", *args],
        cwd=ROOT,
        env={**os.environ, "CARGO_TARGET_DIR": str(OUT / "build")},
        check=True,
    )


def build(crate, bootstrap, *, wide=False):
    original = stage(crate)
    main = ROOT / "src/main.rs"
    text = main.read_text()
    require(text.count(ENTRY) == 1, "unexpected entry")
    marker = ROOT / "src/bin/identity.rs"
    marker.parent.mkdir(exist_ok=True)
    record = {}
    for host in ("T", "U"):
        owner = host == "U"
        (ROOT / "Cargo.toml").write_text(manifest(owner))
        tag = "unslow" if owner else "tokio"
        lock = HERE / (tag + ".lock")
        if bootstrap:
            shutil.copyfile(
                OUT / "tokio.lock" if owner else ROOT / "original.lock", ROOT / "Cargo.lock"
            )
            cargo("tree", "--edges", "normal,build", "--depth", "0")
        else:
            shutil.copyfile(lock, ROOT / "Cargo.lock")
        saved = OUT / (tag + ".lock")
        shutil.copyfile(ROOT / "Cargo.lock", saved)
        require(graph(OUT / "tokio.lock") == graph(saved), "different dependency closures")
        for suffix, entry in (WIDE_ATTRS if wide else ATTRS).items():
            name = host + suffix
            main.write_text(text.replace(ENTRY, entry))
            # Separate binary, same attribute and direct dependency. No extra code
            # runs inside the measured client.
            proof = "tokio::worker_id().is_some()" if owner else "false"
            marker.write_text(
                entry
                + "\n"
                + """async fn main() {
    let h = tokio::runtime::Handle::current();
    println!("{} {}", std::any::type_name_of_val(&h), h.metrics().num_workers());
    let job = tokio::spawn(async { PROOF });
    println!("{}",job.await.unwrap());
}
""".replace("PROOF", proof)
            )
            print("start", name, flush=True)
            cargo("build", "--locked", "--release", "--bin", "oha", "--bin", "identity")
            executable = OUT / ("oha-" + name)
            shutil.copy2(OUT / "build/release/oha", executable)
            mask = "4" if suffix == "1" else "4,5,6"
            if wide:
                mask = ",".join(str(i) for i in range(32))
            info = subprocess.check_output(
                ["taskset", "-c", mask, OUT / "build/release/identity"],
                env={**os.environ, "TOKIO_WORKER_THREADS": str(len(mask.split(",")))},
                text=True,
            ).split()
            n = len(mask.split(","))
            workers = 4 * n if name == "U" else n
            require(
                info[0].split("::")[0] == ("unslow" if owner else "tokio")
                and info[1:] == [str(workers), str(owner).lower()],
                info,
            )
            require(main.read_text().replace(entry, ENTRY) == text, "edited application")
            for path, digest in original.items():
                require(path == "src/main.rs" or sha(ROOT / path) == digest, path)
            record[name] = dict(
                binary=sha(executable), main=sha(main), entry=entry, identity=info, lock=sha(saved)
            )
            print(name, record[name], flush=True)
            (OUT / "identity.json").write_text(
                json.dumps(dict(original=original, arms=record), indent=2, sort_keys=True) + "\n"
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("crate", type=Path)
    p.add_argument("--wide", action="store_true", help="default and explicit 32-worker controls")
    p.add_argument(
        "--bootstrap", action="store_true", help="record lockfiles when preparing the experiment"
    )
    args = p.parse_args()
    build(args.crate, args.bootstrap, wide=args.wide)
