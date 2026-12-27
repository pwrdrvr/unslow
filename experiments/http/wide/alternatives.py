"""Compare one configuration with every alternative on the other runtime in its block."""

import argparse
from collections import Counter, defaultdict
import gzip

import explore
import report
from run import require
import screen

TABLE = explore.WIDE / "alternatives.csv.gz"
FIXED = explore.SAME_WORK


def groups():
    """Keep distinct runs, policies, masks, generators and endpoints apart."""
    work = defaultdict(dict)
    for folder, study, contrasts in explore.datasets():
        for (_, _, a, b), pairs in contrasts.items():
            if a[0] + b[0] not in ("TU", "SH") or a[1:] != b[1:]:
                continue
            info = explore.describe(folder, study, a, b, pairs[0][0])
            if info["demand"]:
                continue
            key = tuple(info[k] for k in FIXED)
            seed = pairs[0][0]["spec"]["seed"]
            options = work[key, seed]
            require((a, b) not in options, "duplicate configuration")
            options[a, b] = pairs

    for key, seed in sorted(work):
        pool = work[key, seed]
        if len(pool) > 1:
            yield dict(zip(FIXED, key, strict=True), seed=seed), pool


def align(pool):
    """Pair only repeated work from the same order seed and block."""
    t, u = {}, {}
    anchor = next(iter(pool.values()))[0][0]
    for a, b in sorted(pool):
        require(a not in t and b not in u, "duplicate label")
        t[a], u[b] = [], []
        require(len(pool[a, b]) == 8, "expected eight blocks")
        for i, pair in enumerate(pool[a, b]):
            for r, arm in zip(pair, (t[a], u[b]), strict=True):
                s = r["spec"]
                require(s["block"] == i, "wrong block")
                for k in (
                    "seed",
                    "case",
                    "panel",
                    "route",
                    "jobs",
                    "lanes",
                    "size",
                    "policy",
                    "qps",
                ):
                    require(s.get(k) == anchor["spec"].get(k), "unmatched " + k)
                for k in ("machine", "masks", "mask"):
                    require(r.get(k) == anchor.get(k), "unmatched " + k)
                require(r["load"]["warm"] == anchor["load"]["warm"], "warmup")
                arm.append(report.costs(r))
    return t, u


def score(candidate, references):
    """For each metric, report the change against the best reference on that metric."""
    require(len(references) >= 2, "need at least two alternatives")
    ratios = {
        arm: screen.compare(list(zip(series, candidate, strict=True)))
        for arm, series in references.items()
    }
    fields = {}
    limits = []
    for i, k in enumerate(screen.FIELDS):
        # Rate is the only metric where higher is better.
        arm = (min if k == "rate" else max)(sorted(ratios), key=lambda a: ratios[a][i])
        v = ratios[arm][i]
        limits.append(v)
        fields[k + "_against"] = arm
        fields[k + "_pct"] = round((v - 1) * 100, 5)
    return dict(
        result=screen.verdict(limits),
        lower_cpu_faster=int(limits[0] < 1 < limits[1]),
        **fields,
    )


def evaluate(meta, pool):
    stock, unslow = align(pool)
    for a, b in sorted(pool):
        for runtime, candidate, matched, own, opposite in (
            ("unslow", b, a, unslow, stock),
            ("tokio", a, b, stock, unslow),
        ):
            data = score(own[candidate], opposite)
            pair = list(zip(opposite[matched], own[candidate], strict=True))
            ratios = screen.compare(pair)
            yield dict(
                **meta,
                runtime=runtime,
                candidate=candidate,
                matched=matched,
                alternatives=" ".join(sorted(opposite)),
                matched_result=screen.verdict(ratios),
                matched_lower_cpu_faster=int(ratios[0] < 1 < ratios[1]),
                **data,
            )


def save(check):
    rows = [r for meta, p in groups() for r in evaluate(meta, p)]
    data = report.table(rows).encode()
    if check:
        require(gzip.decompress(TABLE.read_bytes()) == data, "changed comparison")
    else:
        with TABLE.open("xb") as f:
            f.write(gzip.compress(data, mtime=0))
    return rows


def summarize(rows):
    joined = defaultdict(list)
    for r in rows:
        key = tuple(r[k] for k in (*FIXED, "runtime", "candidate"))
        joined[key].append(r)
    counts = defaultdict(Counter)
    require(bool(joined), "no comparisons")
    for pair in joined.values():
        require(len(pair) == 2 and pair[0]["seed"] != pair[1]["seed"], "two orders")
        require(pair[0]["alternatives"] == pair[1]["alternatives"], "changed options")
        c = counts[pair[0]["runtime"]]
        c["tested"] += 1
        for k in ("matched_lower_cpu_faster", "lower_cpu_faster"):
            c[k] += all(r[k] for r in pair)
        for k in ("matched_result", "result"):
            c[k] += all(r[k] == "win" for r in pair)
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    for name, c in summarize(save(parser.parse_args().check)).items():
        print(name, dict(c))
