"""How much of the gap to linear speedup is extra CPU versus unused capacity?"""
import argparse
import csv
import io
import math
from collections import defaultdict
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "scripts"))
from results import BUDGETS, HOSTS, NAMES, ROOT, check  # noqa: E402
from bench import require  # noqa: E402


def totals(runs):
    require(len(runs) == 6, "six equal-work processes required")
    jobs = sum(int(r["jobs"]) for r in runs)
    def cost(field, unit=1):
        return unit * sum(int(r[field]) for r in runs) / jobs
    wall = cost("wall_ns")
    user = cost("user_us", 1000)
    system = cost("sys_us", 1000)
    return dict(jobs=jobs, wall=wall, user=user, system=system, cpu=user + system,
                cores=(user + system) / wall, mps=1000 / wall, switches=cost("switches"),
                p99=median(int(r["p99_ns"]) for r in runs),
                p999=median(int(r["p999_ns"]) for r in runs))


def bridge(a, b, width):
    """Break the gap from linear scaling into elapsed ns/job at target width."""
    require(a["jobs"] == b["jobs"], "changed work")
    gap = b["wall"] - a["wall"] / width
    user = (b["user"] - a["user"]) / width
    system = (b["system"] - a["system"]) / width
    unused = ((width * b["wall"] - b["cpu"]) - (a["wall"] - a["cpu"])) / width
    require(math.isclose(gap, user + system + unused, abs_tol=1e-8), "broken cost identity")
    return dict(speedup=a["wall"] / b["wall"], efficiency_pct=100 * a["wall"] / b["wall"] / width,
                cpu_ratio=b["cpu"] / a["cpu"], p99_ratio=b["p99"] / a["p99"],
                p999_ratio=b["p999"] / a["p999"], elapsed_gap=gap, user_gap=user,
                system_gap=system, unused_gap=unused)


def attribution(ones, targets):
    # The trial number fixes scheduler order across widths. Width order
    # itself was fixed, so the range is descriptive.
    base = {r["trial"]: r for r in ones}
    shares = []
    for b in targets:
        a = base[b["trial"]]
        user = int(b["user_us"]) - int(a["user_us"])
        system = int(b["sys_us"]) - int(a["sys_us"])
        if user + system > 0:
            shares.append(100 * user / (user + system))
    values = dict(extra_cpu_trials=len(shares))
    if len(shares) == len(targets):
        values.update(min_user_share_pct=min(shares), max_user_share_pct=max(shares))
    else:
        values.update(min_user_share_pct="", max_user_share_pct="")
    return values


def study():
    signatures = {}
    for host in HOSTS:
        with (ROOT / host / "pinned.csv").open() as f:
            rows = list(csv.DictReader(f))
        check(rows)
        groups = defaultdict(list)
        for r in rows:
            profile = r["profile"]
            shape = tuple(r[k] for k in ("case", "jobs", "clients", "width", "rounds", "checksum"))
            require(signatures.setdefault(profile, shape) == shape, "changed work or result")
            groups[profile, r["engine"], int(r["budget"])].append(r)
        costs = {k: totals(data) for k, data in groups.items()}
        for profile in signatures:
            stock = costs[profile, "tokio", 1]
            for engine in NAMES:
                own = costs[profile, engine, 1]
                for n in BUDGETS:
                    b = costs[profile, engine, n]
                    common = bridge(stock, b, n)
                    same = costs[profile, "tokio", n]
                    values = dict(host=host, case=profile, engine=engine, cpus=n, **b,
                                  **bridge(own, b, n), vs_stock_one=common["speedup"],
                                  vs_stock_one_cpu=common["cpu_ratio"],
                                  vs_stock_same=same["wall"] / b["wall"],
                                  vs_stock_same_cpu=b["cpu"] / same["cpu"],
                                  **attribution(groups[profile, engine, 1], groups[profile, engine, n]))
                    yield {k: round(v, 6) if isinstance(v, float) else v for k, v in values.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rows = list(study())
    output = io.StringIO()
    writer = csv.DictWriter(output, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path = HERE / "scaling.csv"
    if args.check:
        require(path.read_bytes() == output.getvalue().encode(), "scaling.csv differs")
    else:
        path.write_bytes(output.getvalue().encode())
    print("Verified", len(rows), "settings from", len(rows) * 6, "affinity runs")


if __name__ == "__main__":
    main()
