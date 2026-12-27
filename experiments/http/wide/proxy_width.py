"""Pingora pool widths with all processes on the same masks as proxy32."""

import argparse
from collections import defaultdict
import gzip
from pathlib import Path
from statistics import median

import orders
import report
import run
import screen
from proxy import reuse
from wide import effects, upstream

SEEDS = (261227333, 261227334)
WIDTHS = (4, 8, 16, 32)


def cases(smoke=False):
    arms = [(engine, n) for n in WIDTHS for engine in "TU"]
    for seed in SEEDS:
        for block in range(1 if smoke else 8):
            for policy in orders.shuffle(reuse.POLICIES, seed, block, "pool"):
                labels = orders.order(arms, seed, block, policy, "workers")
                for pos, (engine, n) in enumerate(labels):
                    yield dict(
                        seed=seed,
                        stage="proxy",
                        panel="proxy32",
                        case="128",
                        lanes=128,
                        width=n,
                        position=pos,
                        block=block,
                        arm=engine,
                        policy=policy,
                        smoke=smoke,
                        jobs=1024 if smoke else 40960,
                    )


def grouped(rows):
    slots = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        key = (str(s["seed"]), s["policy"], s["block"])
        arm = s["arm"] + str(s["width"])
        run.require(arm not in slots[key], "duplicate configuration")
        slots[key][arm] = r
    groups = defaultdict(list)
    # Include each same-width comparison and all smaller pools against 32.
    comparisons = [(f"T{n}", f"U{n}") for n in WIDTHS]
    comparisons += [(a + str(n), b + "32") for n in WIDTHS[:-1] for a, b in ("TU", "TT", "UU")]
    for (seed, policy, _), slot in sorted(slots.items()):
        run.require(len(slot) == 8, "partial block")
        for before, after in comparisons:
            groups[seed, policy, before, after].append((slot[before], slot[after]))
    return groups


def persistent(r):
    # A per-client key partitions origin sockets. In the shared pool,
    # equal counts alone cannot prove a 1:1 mapping to clients.
    c, w, n = r["catalog"], r["web"], r["lanes"]
    return (
        w["policy"] == "per-client"
        and w["timed_opens"] == 0
        and w["warm_opens"] == c["connections"] == n
        and c["min_calls"] == c["max_calls"] == r["jobs"] // n + 8
    )


def persistence(groups):
    # A descriptive sensitivity conditioned on a measured outcome. Preserve
    # every primary pair even where only one endpoint opened an extra socket.
    for (seed, case, before, after), pairs in groups.items():
        if case != "per-client" and not (
            before.endswith("-per-client") and after.endswith("-per-client")
        ):
            continue
        run.require(len(pairs) == 8, "partial group")
        both = [(a, b) for a, b in pairs if persistent(a) and persistent(b)]
        for metric in screen.FIELDS:
            changes = [
                100 * (report.costs(b)[metric] / report.costs(a)[metric] - 1) for a, b in both
            ]
            yield dict(
                seed=seed,
                case=case,
                before=before,
                after=after,
                pairs=len(pairs),
                persistent_before=sum(persistent(a) for a, b in pairs),
                persistent_after=sum(persistent(b) for a, b in pairs),
                both=len(both),
                metric=metric,
                median_pct=round(median(changes), 4) if changes else "",
                improved=sum(v > 0 if metric == "rate" else v < 0 for v in changes),
                passed=sum(
                    screen.verdict(screen.compare([(report.costs(a), report.costs(b))])) == "win"
                    for a, b in both
                ),
            )


def replay(root, check, initial=False):
    name = "upstream" if initial else "proxy-width"
    schedule = upstream.cases if initial else cases
    rows = upstream.read(root / (name + ".jsonl.gz"), schedule())
    groups = upstream.grouped(rows) if initial else grouped(rows)
    data = {"persistent": persistence(groups)}
    if not initial:
        metrics = list(report.paired(rows, grouping=grouped))
        data.update(
            counts=upstream.counts(rows),
            pairs=metrics,
            screen=screen.evaluate(rows, grouping=grouped),
            orders=effects.sensitivity(groups),
        )
        report.grid(metrics, show_all=True)
    for suffix, series in data.items():
        body = report.table(series).encode()
        path = root / f"{name}-{suffix}.csv.gz"
        if check:
            run.require(gzip.decompress(path.read_bytes()) == body, "different " + suffix)
        else:
            with path.open("xb") as f:
                f.write(gzip.compress(body, mtime=0))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--collect", action="store_true")
    p.add_argument("--smoke", action="store_true")
    p.add_argument(
        "--initial", action="store_true", help="sensitivity on the previous fixed-width archive"
    )
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.collect:
        upstream.collect(a.path, a.smoke, schedule=cases)
    else:
        replay(a.path, a.check, a.initial)
