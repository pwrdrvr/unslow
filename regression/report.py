"""Per-pattern evidence. Do not pool unrelated workloads into one score."""
import argparse
from collections import defaultdict
import csv
import math
from pathlib import Path
from statistics import median
import sys

from run import read, require


def bounds(xs):
    """Conservative sign interval for the population median, coverage >= 95%."""
    n = len(xs)
    k = 0
    while k < n and 2 * sum(math.comb(n, i) for i in range(k + 1)) <= 0.05 * 2**n:
        k += 1
    if not k:
        return None, None
    xs = sorted(xs)
    return xs[k - 1], xs[-k]


def cost(row):
    count = row["ops"]
    cpu = row.get("server_cpu_ns", 1000 * (row["sys_us"] + row["user_us"]))
    wall = row["wall_ns"]
    if "offered" in row:
        # A bounded server cannot earn apparent throughput by skipping arrivals.
        wall = max(wall, row["offered"] * 1e9 / row["rate"])
    result = dict(cpu=cpu / count, wall=wall / count,
                  cores=cpu / row["wall_ns"], switches=row["switches"] / count,
                  user=row["user_us"] * 1000 / count, system=row["sys_us"] * 1000 / count)
    if row["sys_us"] + row["user_us"]:
        result["kernel"] = 100 * row["sys_us"] / (row["sys_us"] + row["user_us"])
    for k in ("mach_calls", "unix_calls", "remote_polls", "pre_stall", "rescued", "requester_changes"):
        if row.get(k) is not None:
            result[k] = row[k] / count
    if "cancelled" in row:
        result["cancelled_pct"] = row["cancelled"] * 100 / count
    if "short_wait" in row:
        result["wait99"] = row["short_wait"]["p99_ns"]
    if "dispatch" in row:
        result["dispatch99"] = row["dispatch"]["p99_ns"]
        result["late_pct"] = row["late_ticks"] * 100 / count
    if "background" in row:
        result["background"] = row["background"]
    if "dropped" in row:
        result["drop_pct"] = row["dropped"] * 100 / row["offered"]
    if "late99_ns" in row:
        result["late99"] = row["late99_ns"]
        result["client_cpu"] = row["driver_cpu_ns"] / count
    for key, prefix in (("primary", ""), ("secondary", "second_")):
        data = row.get(key)
        if data:
            for k in ("p50", "p95", "p99", "p999"):
                result[prefix + k] = data[k + "_ns"]
    return result


def comparison(pairs, metric, band):
    """Offset per complete randomized block. Positive = more cost."""
    if not all(a.get(metric, 0) > 0 and b.get(metric, 0) > 0 for a, b, _ in pairs):
        return {"decision": "unresolved"}
    changes = [100 * (b[metric] / a[metric] - 1) for a, b, _ in pairs]
    lo, hi = bounds(changes)
    orders = [[delta for delta, (_, _, after) in zip(changes, pairs) if after == flag]
              for flag in (False, True)]
    strata = [median(x) if x else None for x in orders]
    decision = "uncertain"
    if lo is not None and len(orders[0]) == len(orders[1]):
        if hi < -band and max(strata) < 0:
            decision = "lower"
        elif lo > band and min(strata) > 0:
            decision = "higher"
        elif lo >= -band and hi <= band:
            decision = "within"
    return dict(delta=median(changes), lo=lo, hi=hi,
                wins=sum(x < 0 for x in changes), first=strata[0], last=strata[1],
                decision=decision)


def verdict(row):
    if row["smoke"]:
        return "smoke only"
    if row.get("drops", 0) or row.get("base_drops", 0):
        return "check drops"
    checks = [row[f"{k}_decision"] for k in row["gates"]]
    if "higher" in checks:
        return "tradeoff" if "lower" in checks else "loss"
    if "unresolved" in checks or "uncertain" in checks:
        if row["cpu_decision"] == "lower":
            return "CPU down, open"
        return "open"
    if row["thin_tail"]:
        return "thin tails"
    if all(x == "within" for x in checks):
        return "within bands"
    return "win"


def cells(data):
    groups = defaultdict(dict)
    for batch in data:
        job = batch["job"]
        for position, r in enumerate(batch["rows"]):
            g = groups[r["suite"], r["case"], r["workers"], r["arm"]]
            require(job["block"] not in g, "duplicate trial")
            g[job["block"]] = r, cost(r), position
    return groups


def baseline(suite, arm, basis):
    if suite == "control":
        return "os"
    if suite == "rayon":
        return "rayon"
    if suite == "bridge":
        engine, policy = arm.split("-")
        if basis == "placement":
            return engine + "-shared"
        if basis == "executor":
            return "tokio-" + policy
        return "tokio-shared"
    return "tokio"


def summarize(header, data, basis="combined"):
    groups = cells(data)
    machine = defaultdict(list)
    for bundle in data:
        if "machine_cpu" in bundle:
            j = bundle["job"]
            machine[j["suite"], j["case"], j["workers"]].append(bundle["machine_cpu"])
    for (suite, case, n, arm), trials in sorted(groups.items()):
        base = baseline(suite, arm, basis)
        control = groups.get((suite, case, n, base))
        raw = [r for r, _, _ in trials.values()]
        metrics = [m for _, m, _ in trials.values()]
        item = dict(suite=suite, case=case, workers=n, arm=arm, base=base,
                    blocks=len(raw), smoke=header["plan"]["smoke"], rounds=raw[0]["rounds"],
                    ops=median(r["ops"] for r in raw), min_samples=min(
                        (r.get("primary") or {}).get("count", 0) for r in raw))
        windows = machine[suite, case, n]
        if windows:
            # Each observation covers every arm, including process startup.
            item["machine_windows"] = len(windows)
            item["machine_steal_pct"] = (100 * sum(w["steal"] for w in windows)
                                         / sum(w["ticks"] for w in windows))
            item["max_window_steal_pct"] = max(100 * w["steal"] / w["ticks"] for w in windows)
        item["gates"] = ["cpu", "wall"]
        item["thin_tail"] = False
        for key, prefix in (("primary", ""), ("secondary", "second_")):
            if raw[0].get(key):
                item["gates"] += [prefix + "p50", prefix + "p99"]
                item["thin_tail"] |= min(r[key]["count"] for r in raw) < 100
        if suite in ("http", "ticks"):
            item["drops"] = sum(r["dropped"] for r in raw)
        for k in sorted(set.intersection(*(set(m) for m in metrics))):
            item[k] = median(m[k] for m in metrics)
        single = groups.get((suite, case, 1, arm))
        if single:
            require(trials.keys() == single.keys(), "missing width trial")
            same_work = all(r["ops"] == single[i][0]["ops"] for i, (r, _, _) in trials.items())
            if same_work and suite not in ("control", "http", "ticks", "remote") and case not in (
                    "saturated", "reopen", "find-middle", "idle", "inject", "paced"):
                item["speedup"] = median(single[i][1]["wall"] / m["wall"]
                                         for i, (_, m, _) in trials.items())
                item["efficiency"] = item["speedup"] / n
        if base == arm:
            item["verdict"] = "reference"
        elif not control:
            item["verdict"] = "no reference"
        else:
            require(trials.keys() == control.keys(), "missing control block")
            pairs = [(control[i][1], m, p > control[i][2]) for i, (_, m, p) in trials.items()]
            for key in item["gates"] + ["switches", "mach_calls", "unix_calls", "system"]:
                band = 5 if key in ("cpu", "wall") else 10
                item.update({f"{key}_{k}": value for k, value in comparison(pairs, key, band).items()})
            if suite in ("http", "ticks"):
                item["base_drops"] = sum(r["dropped"] for r, _, _ in control.values())
            item["verdict"] = verdict(item)
        del item["gates"]
        yield {k: round(v, 6) if isinstance(v, float) else v for k, v in item.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--basis", choices=("combined", "executor", "placement"), default="combined")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    rows = list(summarize(*read(args.path), basis=args.basis))
    if args.compact:
        keys = ("suite case workers arm base blocks ops cpu wall p99 second_p99 kernel "
                "switches mach_calls cpu_delta wall_delta p99_delta drops speedup machine_steal_pct verdict").split()
    else:
        keys = list(dict.fromkeys(k for row in rows for k in row))
    writer = csv.DictWriter(sys.stdout, fieldnames=keys, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
