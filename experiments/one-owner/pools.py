"""Compare engines within the same executable and budget in the six-way run."""

from collections import defaultdict
from itertools import product
from statistics import median

from score import HERE, bench, binaries, load, table
from results import classify

KEYS = ("cpu_ns_job", "jobs_sec", "p99_ns", "p999_ns")
ENGINE_PAIRS = (("tokio", "unslow1"), ("tokio", "unslow4"), ("unslow1", "unslow4"))


def ratios(a, b):
    return {k + "_ratio": b[k] / a[k] for k in KEYS}


def center(group, omit=None):
    rows = [v for k, v in group.items() if k != omit]
    return {k: median(r[k] for r in rows) for k in rows[0]}


def compare(rows):
    cells = defaultdict(dict)
    for row in rows:
        key = row["variant"], row["profile"], int(row["allowed"]), row["engine"]
        group = cells[key]
        block = int(row["block"])
        bench.require(block not in group, "duplicate block")
        group[block] = {
            k: float(row[k])
            for k in (
                *KEYS,
                "p50_ns",
                "switches",
                "cores",
                "moves",
                "parks",
                "stall_moves",
                "overload_moves",
                "delay_moves",
            )
            if row[k]
        }
        for field in ("user", "sys"):
            group[block][field + "_ns_job"] = 1000 * int(row[field + "_us"]) / int(row["jobs"])
    for version, case, n, (left, right) in product(
        ("base", "both"), bench.PROFILES, (1, 4, 8), ENGINE_PAIRS
    ):
        a, b = [cells[version, case, n, arm] for arm in (left, right)]
        bench.require(a.keys() == b.keys() == set(range(6)), "missing block")
        x, y = center(a), center(b)
        full = ratios(x, y)
        decision = classify(full)
        within = [ratios(a[i], b[i]) for i in range(6)]
        same = sum(classify(r) == decision for r in within)
        omit = sum(classify(ratios(center(a, i), center(b, i))) == decision for i in range(6))
        yield dict(
            variant=version,
            profile=case,
            budget=n,
            reference=left,
            engine=right,
            verdict=decision,
            pairs_same=same,
            omissions_same=omit,
            **{k: round(v, 6) for k, v in full.items()},
            **{k + "_paired": round(median(r[k] for r in within), 6) for k in full},
            **{"before_" + k: x.get(k, "") for k in y},
            **{"after_" + k: v for k, v in y.items()},
        )


if __name__ == "__main__":
    print(table(compare(load(HERE, "pool", binaries(HERE)))).decode(), end="")
