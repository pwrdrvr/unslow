"""Compare the same initial HTTP settings across machines without pooling timings."""

import argparse
from collections import Counter, defaultdict

import explore
import report
from run import require
import screen

RAW = explore.WIDE / "replication.csv"


def key(item):
    return tuple(
        (k, item[k])
        for k in (
            "study",
            "panel",
            "route",
            "layout",
            "workers",
            "lanes",
            "generator",
            "jobs",
            "warm",
            "endpoint",
            "demand",
            "server",
            "load",
            "third",
            "stock",
            "unslow",
            "key",
        )
    )


def summarize(items):
    groups = defaultdict(dict)
    for item in items:
        if item["study"] not in ("Initial", "Long echo"):
            continue
        hosts = groups[key(item)]
        require(item["host"] not in hosts, "duplicate machine")
        hosts[item["host"]] = item["runs"]
    for setting, hosts in sorted(groups.items()):
        require(set(hosts) == set(explore.HOSTS), "missing machine")
        info = dict(setting)
        require(
            len({tuple(r["seed"] for r in data) for data in hosts.values()}) == 1,
            "different orders",
        )
        runs = [r for h in explore.HOSTS for r in hosts[h]]
        require(len(runs) == 6, "incomplete")
        result = dict(info)
        for host in explore.HOSTS:
            result[host] = "/".join(r["result"] for r in hosts[host])
        for i, field in enumerate(screen.FIELDS):
            changes = [r["changes"][i] for r in runs]
            result[field + "_min_pct"] = min(changes)
            result[field + "_max_pct"] = max(changes)
        result["passes"] = sum(r["result"] == "win" for r in runs)
        result["losses"] = sum(r["result"] == "loss" for r in runs)
        result["cost_and_rate"] = sum(r["changes"][0] < 0 < r["changes"][1] for r in runs)
        result["cpu_rate_p99_pairs"] = sum(r["directions"] or 0 for r in runs)
        result["pair_passes"] = sum(r["blockWins"] or 0 for r in runs)
        result["pass_after_omission"] = sum(r["stable"] or 0 for r in runs)
        elapsed = explore.METRICS.index("elapsed_ms")
        windows = [m[elapsed] for r in runs for m in r["med"]]
        result["min_window_ms"] = round(min(windows), 3)
        result["max_window_ms"] = round(max(windows), 3)
        if info["demand"]:
            result["classification"] = "paced"
            for k in (
                "passes",
                "losses",
                "cost_and_rate",
                "cpu_rate_p99_pairs",
                "pair_passes",
                "pass_after_omission",
            ):
                result[k] = ""
        else:
            result["classification"] = (
                "all win"
                if result["passes"] == 6
                else "all loss"
                if result["losses"] == 6
                else "other"
            )
        yield result


def save(data, check):
    records = list(summarize(data["items"]))
    body = report.table(records).encode()
    if check or RAW.exists():
        require(RAW.read_bytes() == body, "replication table changed")
    else:
        with RAW.open("xb") as f:
            f.write(body)
    print(dict(Counter(r["classification"] for r in records)))
    print("Six improved CPU and rate medians", sum(r["cost_and_rate"] == 6 for r in records))
    for r in records:
        if r["classification"] == "all win" or r["study"] == "Long echo":
            print(
                r["study"],
                r["panel"],
                r["route"],
                r["passes"],
                r["cpu_rate_p99_pairs"],
                r["pair_passes"],
                r["pass_after_omission"],
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    save(explore.compile_data(), parser.parse_args().check)
