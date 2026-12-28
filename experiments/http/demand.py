"""Separate observed rate at fixed concurrency from cost and tails at offered load."""

import argparse
from collections import Counter
import csv
from statistics import median
import sys

import explore
from run import require


def by_order(meta, seed, pairs):
    """One row per randomized order. All metrics keep the same eight pairs."""
    require(len(pairs) == 8 and all(len(p) == 2 for p in pairs), "expected eight pairs")
    target = meta["demand"]
    require(target >= 0, "negative demand")
    row = dict(meta, seed=seed, mode="paced" if target else "uncapped")
    arms = list(zip(*pairs, strict=True))
    for side, arm in zip(("t", "u"), arms, strict=True):
        for field in (
            "rate",
            "elapsed_ms",
            "total_cpu_ns",
            "web_cpu_ns",
            "load_cpu_ns",
            "p50_us",
            "p99_us",
            "p999_us",
        ):
            row[side + "_" + field] = median(x[field] for x in arm)
        # The same launch, not necessarily identical clock boundaries. CPU
        # may bracket the load subprocess. Do not multiply two medians.
        for part in ("total", "web"):
            row[f"{side}_{part}_cpu_per_elapsed"] = median(
                x[part + "_cpu_ns"] * x["rate"] / 1e9 for x in arm
            )
        row[side + "_min_rate"] = min(x["rate"] for x in arm)

    row["both_reached_98pct"] = (
        sum(min(a["rate"], b["rate"]) >= 0.98 * target for a, b in pairs) if target else None
    )
    row["expensive_faster"] = (
        None
        if target
        else sum(b["rate"] > a["rate"] and b["total_cpu_ns"] > a["total_cpu_ns"] for a, b in pairs)
    )
    row["less_cpu_higher_p99"] = sum(
        b["total_cpu_ns"] < a["total_cpu_ns"] and b["p99_us"] > a["p99_us"] for a, b in pairs
    )
    row["longest_ms"] = max(x["elapsed_ms"] for pair in pairs for x in pair)
    row["under_one_second"] = sum(x["elapsed_ms"] < 1000 for pair in pairs for x in pair)
    for field in ("rate", "total_cpu_ns", "web_cpu_ns", "p50_us", "p99_us", "p999_us"):
        row[field + "_ratio"] = row["u_" + field] / row["t_" + field]
        row[field + "_higher_in"] = sum(b[field] > a[field] for a, b in pairs)
    return row


def collect(page):
    """Reuse the archive reader's disjoint, validated set of launch pairs."""
    for item in page["items"]:
        meta = {k: v for k, v in item.items() if k not in ("runs", "options")}
        rows = []
        for r in item["runs"]:
            pairs = [
                [dict(zip(page["fields"], arm, strict=True)) for arm in pair]
                for pair in r["blocks"]
            ]
            rows.append(by_order(meta, r["seed"], pairs))
        require(len(rows) == len({r["seed"] for r in rows}) == 2, "expected two order seeds")
        yield rows


def summarize(settings):
    totals = Counter()
    for rows in settings:
        mode = rows[0]["mode"]
        totals[mode + "_under_one_second"] += sum(x["under_one_second"] for x in rows)
        totals[mode + "_longest_ms"] = max(
            totals[mode + "_longest_ms"], *(x["longest_ms"] for x in rows)
        )
        if rows[0]["demand"]:
            totals["paced_settings"] += 1
            hits = sum(x["both_reached_98pct"] for x in rows)
            totals["paced_pairs_reaching_98pct"] += hits
            if hits != 16:
                totals["paced_incomplete"] += 1
                continue
            totals["paced_cpu_down_5pct"] += all(x["total_cpu_ns_ratio"] <= 0.95 for x in rows)
            totals["paced_cpu_up_5pct"] += all(x["total_cpu_ns_ratio"] >= 1.05 for x in rows)
            totals["paced_p99_up_5pct"] += all(x["p99_us_ratio"] >= 1.05 for x in rows)
            totals["paced_cpu_down_5pct_but_p99_up_5pct"] += all(
                x["total_cpu_ns_ratio"] <= 0.95 and x["p99_us_ratio"] >= 1.05 for x in rows
            )
        else:
            totals["uncapped_settings"] += 1
            totals["uncapped_rate_down_5pct"] += all(x["rate_ratio"] <= 0.95 for x in rows)
            if all(x["rate_ratio"] >= 1.05 for x in rows):
                totals["uncapped_rate_up_5pct"] += 1
                totals["uncapped_rate_up_5pct_all_pairs_faster"] += all(
                    x["rate_higher_in"] == 8 for x in rows
                )
            totals["uncapped_rate_and_cpu_up_5pct"] += all(
                x["rate_ratio"] >= 1.05 and x["total_cpu_ns_ratio"] >= 1.05 for x in rows
            )
            totals["uncapped_faster_more_cpu_pairs"] += sum(x["expensive_faster"] for x in rows)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", action="store_true", help="print the two rows per configuration")
    args = parser.parse_args()
    rows = list(collect(explore.compile_data()))
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0][0]), lineterminator="\n")
        writer.writeheader()
        for orders in rows:
            writer.writerows(orders)
    else:
        for metric, value in sorted(summarize(rows).items()):
            print(metric, value)


if __name__ == "__main__":
    main()
