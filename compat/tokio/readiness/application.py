"""Build separately labeled setup and reader-placement controls."""
import argparse
import hashlib
from pathlib import Path


HERE = Path(__file__).resolve().parent
ORIGINAL = "4c1b526b1560c9b0014b7238e7917966ff4da9ba14c73c1990622e60841b9b25"
ARMS = ("base", "threshold", "reader", "both")
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


def plan(seeds):
    if len(seeds) < 8:
        raise ValueError("eight seeds required")
    for block, seed in enumerate(seeds[:8]):
        order = ORDERS[block % 4]
        if block >= 4:
            order = order[::-1]
        for position, k in enumerate(order):
            yield block, seed, position, ARMS[k]


def edit(code, name):
    if hashlib.sha256(code.encode()).hexdigest() != ORIGINAL or name not in ARMS:
        raise ValueError("unexpected readiness client")
    if name in ("threshold", "both"):
        key = ".worker_threads(WIDTH)"
        if code.count(key) != 1:
            raise ValueError("budget setup")
        code = code.replace(key, key + "\n            .overload_threshold(16)")
    if name in ("reader", "both"):
        key = "tokio::spawn(sentinel(reader, tx))"
        if code.count(key) != 1:
            raise ValueError("reader")
        code = code.replace(key, key.replace("tokio::", "upstream::"))
    return code


def stage(tree):
    source = tree / "source/benches/examples/scheduler_wait.rs"
    code = source.read_bytes().decode()
    manifest = tree / "owner/Cargo.toml"
    baseline = manifest.read_text().split("\n# Reader placement\n")[0]
    extra = "\n# Reader placement\n"
    for arm in ARMS[1:]:
        path = tree / "owner" / f"{arm}.rs"
        path.write_text(edit(code, arm))
        extra += f'\n[[example]]\nname = "wait_{arm}"\npath = "{path.name}"\n'
    extra += '\n[[test]]\nname = "reader_placement"\npath = "placement.rs"\n'
    (tree / "owner/placement.rs").write_bytes((HERE / "placement.rs").read_bytes())
    manifest.write_text(baseline + extra)
    if source.read_bytes().decode() != edit(code, "base"):
        raise ValueError("original changed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    stage(p.parse_args().tree)
