"""Distinguish a parked sender from a sender waiting on this peer."""
import argparse
from pathlib import Path
import pairs

TRIALS = {"timer": ("base", "parks", "replies"), "return": ("base", "replies", "linked")}
CELLS = [
    ("local", 1, 65536), ("split", 1, 32768), ("sync", 1, 2048),
    ("switch", 1, 4096), ("mixed", 1, 2048), ("timer", 1, 256), ("paced", 1, 256),
    ("local", 8, 200000), ("split", 8, 200000)
]

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("series", choices=TRIALS)
    p.add_argument("data", type=Path)
    p.add_argument("--bin", type=Path, help="collect new data with these binaries first")
    args = p.parse_args()
    labels = TRIALS[args.series]
    if args.bin:
        pairs.run(args.bin, args.data, labels, CELLS)
    pairs.report(args.data, labels, CELLS)
