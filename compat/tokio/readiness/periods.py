"""Distinguish late waves, their positions, and maxima across whole launches."""
import argparse
from pathlib import Path

from report import HERE, PERIOD, check, series, table, windows


def counts(waves):
    timeline = [(i, origin, stamps["due_complete"][0])
                for i, (origin, _, _, stamps) in enumerate(windows(waves))]
    i, origin, latency = max(timeline, key=lambda entry: entry[-1])
    result = dict(waves=len(timeline), max_index=i, max_origin=origin, due_complete_max_ns=latency,
                  past_next_due_max_ns=max(0, latency - PERIOD))
    for periods in (1, 2, 3):
        limit = periods * PERIOD
        n = sum(t > limit for _, _, t in timeline)
        result[f"waves_over_{periods}"] = n
        result[f"max_over_{periods}"] = int(latency > limit)
        check(bool(n) == (latency > limit), "count vs peak")
    return result


def processes(root):
    base = None
    for study in ("original", "application"):
        for index, (r, waves) in enumerate(series(root / study, study)):
            if r["arm"] == "base":
                base = base or r["binary"]
                check(base == r["binary"], "baseline binary changed")
            yield dict(study=study, launch=index, block=r["block"], position=r["pos"],
                       arm=r["arm"], seed=r["seed"], before_ns=r.get("before_ns", ""),
                       after_ns=r.get("after_ns", ""), **counts(waves),
                       wall_s=r["wall"], user_s=r["user"], sys_s=r["sys"],
                       voluntary=r["vol"], involuntary=r["invol"],
                       steal_ticks=r["steal_ticks"], host_ticks=r["host_ticks"])


def replay(root, write=False):
    data = list(processes(root))
    raw = table(data)
    path = root / "periods.csv"
    if write:
        path.write_bytes(raw)
    else:
        check(raw == path.read_bytes(), "periods")
    for study in ("original", "application"):
        group = [r for r in data if r["study"] == study]
        for p in (1, 2, 3):
            peaks = sum(r[f"max_over_{p}"] for r in group)
            slow = sum(r[f"waves_over_{p}"] for r in group)
            print(study, "due to last completion >", p * PERIOD, "ns", slow, "waves in",
                  peaks, "process" if peaks == 1 else "processes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=HERE)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    replay(args.directory, args.write)
