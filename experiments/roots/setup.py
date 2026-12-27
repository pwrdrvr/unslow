"""Add two setup arguments to copies of the wait and compare examples."""
import argparse
import hashlib
from pathlib import Path


WAIT = "4c1b526b1560c9b0014b7238e7917966ff4da9ba14c73c1990622e60841b9b25"
BENCH = "4be6cc3a9d7a2c718f9f018d894448d8bd1d32bb1f2eb6a275436e49aa20c9c1"
ARGS = """
            .overload_threshold(std::env::var("UNSLOW_DEPTH").unwrap().parse().unwrap())
            .block_on_batching(std::env::var("UNSLOW_BATCH").unwrap().parse().unwrap())"""


def changed(path, sha, anchor):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha or raw.count(anchor.encode()) != 1:
        raise ValueError("input changed")
    out = raw.decode().replace(anchor, anchor + ARGS)
    if out.replace(ARGS, "").encode() != raw:
        raise ValueError("unexpected change outside builder")
    return out


def stage_wait(tree):
    source = tree / "source/benches/examples/scheduler_wait.rs"
    wait = changed(source, WAIT, ".worker_threads(WIDTH)")
    new = tree / "owner/root_wait.rs"
    new.write_text(wait)
    manifest = tree / "owner/Cargo.toml"
    original = manifest.read_text().split("\n# Root placement\n")[0]
    manifest.write_text(original + '\n# Root placement\n[[example]]\n'
                        'name = "root_wait"\npath = "root_wait.rs"\n')


def stage_compare(runtime):
    compare = runtime / "examples/compare.rs"
    inject = changed(compare, BENCH, ".busy_target(100 / factor)")
    (runtime / "examples/root_compare.rs").write_text(inject)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    p.add_argument("runtime", type=Path)
    p.add_argument("--compare-only", action="store_true")
    args = p.parse_args()
    if not args.compare_only:
        stage_wait(args.tree)
    stage_compare(args.runtime)
