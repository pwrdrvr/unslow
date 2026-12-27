"""Sensitivity to launch order and application choice, without removing outliers."""

import argparse
import gzip
from collections import defaultdict
from pathlib import Path
from statistics import median

import report
import run
import screen
from wide import plan, replay, runner


def inline(rows):
    # Match by block even though the route order is shuffled. The path has
    # a one-byte name difference. Item sequence, prices, work and replies agree.
    trials = defaultdict(dict)
    for r in rows:
        s = r["spec"]
        if s["case"] in ("fork", "quote"):
            trials[s["panel"], s["arm"], s["block"]][s["case"]] = r
    groups = defaultdict(list)
    for (p, arm, _), matched in sorted(trials.items()):
        a, b = matched["fork"], matched["quote"]
        for k in ("jobs", "lanes", "qps", "server", "client"):
            run.require(a["spec"][k] == b["spec"][k], "unmatched application")
        for k in ("jobs", "ids", "warm", "sent", "received"):
            run.require(a["load"].get(k) == b["load"].get(k), "unequal workload")
        run.require(a["masks"] == b["masks"], "different affinity")
        groups[p, "basket", arm + "-fork", arm + "-inline"].append((a, b))
    return groups


def change(pairs, k):
    return round(100 * (median(b[k] / a[k] for a, b in pairs) - 1), 4)


def sensitivity(settings, *, measure=replay.measures):
    for (panel, case, a, b), pairs in settings.items():
        pair_metrics = [(measure(x), measure(y)) for x, y in pairs]
        after_first = [x["spec"]["position"] > y["spec"]["position"] for x, y in pairs]
        run.require(sum(after_first) * 2 == len(pairs), "unbalanced first and second")

        def reduce(which):
            return [v for v, f in zip(pair_metrics, after_first, strict=True) if f == which]

        for k in screen.FIELDS:

            def strict(x, y):
                return y[k] > x[k] if k == "rate" else y[k] < x[k]

            d = change(pair_metrics, k)
            earlier, later = (change(reduce(f), k) for f in (True, False))
            yield dict(
                panel=panel,
                case=case,
                before=a,
                after=b,
                metric=k,
                pairs=len(pairs),
                better=sum(strict(x, y) for x, y in pair_metrics),
                change_pct=d,
                after_ran_first_pct=earlier,
                after_ran_later_pct=later,
                both_favor_after=min(earlier, later) > 0
                if k == "rate"
                else max(earlier, later) < 0,
            )


def derive(root, stages=None):
    order_rows = []
    baskets = []
    for seed in plan.SEEDS:
        for stage in stages or plan.PANELS:
            with gzip.open(root / f"{stage}-{seed}.jsonl.gz", "rt") as f:
                rows = runner.read(f, stage, seed)
            settings = replay.grouped(rows)
            order_rows.extend(dict(seed=seed, **r) for r in sensitivity(settings))
            if stage in ("server", "traffic", "client"):
                baskets.extend(dict(seed=seed, **r) for r in report.paired(rows, grouping=inline))
    return order_rows, baskets


def save(root, check, stages=None):
    for name, rows in zip(("orders", "basket"), derive(root, stages), strict=True):
        if not rows:
            continue
        path = root / (name + ".csv.gz")
        result = report.table(rows).encode()
        if check:
            run.require(gzip.decompress(path.read_bytes()) == result, "changed " + name)
        else:
            with path.open("xb") as f:
                f.write(gzip.compress(result, mtime=0))
        print(root.name, name, len(rows), "contrasts")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--check", action="store_true")
    p.add_argument("--stages", nargs="+", choices=plan.PANELS)
    args = p.parse_args()
    save(args.folder, args.check, args.stages)
