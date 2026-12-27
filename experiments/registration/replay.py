"""Check the original five-profile comparison using the shared paired-run validator."""
import csv
import gzip
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]/"scripts"), str(HERE.parent/"peers")]
import recovery

PROFILES = ("chain", "compute", "yield", "fanout", "inject")


def run(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", newline="") as source:
        rows = list(csv.DictReader(source))
    pairs = list(recovery.root(rows, PROFILES))
    for key in ("steal_ticks", "host_ticks"):
        print(key, sum(int(r[key]) for r in rows), file=sys.stderr)
    print("affected windows", sum(int(r["steal_ticks"]) > 0 for r in rows), file=sys.stderr)
    # The existing comparator calls its second build "strict".
    recovery.print_table({k.removesuffix("_strict") + "_candidate" if k.endswith("_strict")
                          else k: v for k, v in pair.items()} for pair in pairs)


if __name__ == "__main__":
    run(Path(sys.argv[1]) if len(sys.argv) == 2 else HERE / "measurements.csv.gz")
