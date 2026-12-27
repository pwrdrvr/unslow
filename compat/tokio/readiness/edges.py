"""Explore order in the archived traces without inferring CPU or queue location."""
import argparse
from collections import Counter
from pathlib import Path

from report import HERE, MS, ORIGINS, SHAPES, check, series, table


def coverage(first, last, wake, poll):
    # Union of the two execution intervals, clipped to [wake, poll].
    def clipped(a, b):
        return max(0, min(poll, b) - max(wake, a))
    return (clipped(*first) + clipped(*last)
            - clipped(max(first[0], last[0]), min(first[1], last[1])))


def classify(wave):
    cell, tasks, _, write, wake, poll, end = wave
    first, last = tasks[0], tasks[-1]
    code = "".join("L" if t[0] < 12 else "S" for t in (last, first))
    overlap = last[2] <= wake <= last[3] <= first[2] < first[3] <= poll
    many = sum(wake < start < poll for _, _, start, _ in tasks) >= 12
    late = poll - wake > MS
    cover = coverage(first[2:], last[2:], wake, poll)
    counts = dict(waves=1, reader_over_ms=end - write > MS, wake_over_ms=late,
                  twelve_starts=many, late_twelve_starts=many and late,
                  last_then_first=overlap, late_last_then_first=overlap and late,
                  late_cover_over_ms=late and cover > MS,
                  late_cover_under_100us=late and cover < MS // 10)
    return ORIGINS[cell // 3], SHAPES[cell % 3], code, counts


def groups(root):
    for study in ("original", "application"):
        for r, waves in series(root / study, study):
            cells = {}
            for wave in waves:
                origin, shape, code, counts = classify(wave)
                for key in ((origin, "all", "all"), (origin, shape, code)):
                    cells.setdefault(key, Counter()).update(counts)
            for (origin, shape, code), values in sorted(cells.items()):
                yield dict(study=study, block=r["block"], arm=r["arm"], origin=origin,
                           shape=shape, last_first=code, **values)


def replay(root, write=False):
    output = table(groups(root))
    path = root / "edges.csv"
    if write:
        path.write_bytes(output)
    else:
        check(output == path.read_bytes(), "event order")
    print("Last and first job order verified in 50 processes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=HERE)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    replay(args.directory, args.write)
