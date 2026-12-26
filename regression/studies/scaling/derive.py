"""How much of the gap to linear speedup is extra CPU versus unused capacity?"""
import argparse
import csv
import io
import math
from collections import defaultdict
from hashlib import sha256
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


DRIVER = HERE.parents[2] / "experiments/bursts/comparison-pinned.csv"
DRIVER_SHA = "f1326dd36dacde41cfd609fc4ace5b5f319d3b36a62f89bd36e38d3d26b83715"


def study(inputs=None):
    signatures = {}
    if inputs is None:
        inputs = {host: ROOT / host / "pinned.csv" for host in HOSTS}
    for host, path in inputs.items():
        with path.open() as f:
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


def step(groups, case, engine):
    """Compare four to eight CPUs. Omit the same scheduler order at both widths."""
    runs = [{r["trial"]: r for r in groups[case, engine, n]} for n in (4, 8)]
    require(len(runs[0]) == 6 and runs[0].keys() == runs[1].keys(), "unpaired width comparison")
    require(len({(r["jobs"], r["checksum"]) for group in runs for r in group.values()}) == 1,
            "changed width inputs")

    def ratios(skip=None):
        a, b = (tuple(r for trial, r in group.items() if trial != skip) for group in runs)
        def wall(rows):
            return sum(int(r["wall_ns"]) for r in rows)
        def cpu(rows):
            return sum(int(r["user_us"]) + int(r["sys_us"]) for r in rows)
        return dict(speedup=wall(a)/wall(b), cpu_ratio=cpu(b)/cpu(a),
                    p99_ratio=median(int(r["p99_ns"]) for r in b)/median(int(r["p99_ns"]) for r in a))

    result = ratios()
    sensitivity = [ratios(label) for label in runs[0]]
    for key in list(result):
        result[key+"_omit_min"] = min(r[key] for r in sensitivity)
        result[key+"_omit_max"] = max(r[key] for r in sensitivity)
    return {k: round(v, 6) for k, v in result.items()}


def steps(inputs):
    for host, path in inputs.items():
        with path.open() as f:
            rows = list(csv.DictReader(f))
        check(rows)
        groups = defaultdict(list)
        for r in rows:
            groups[r["profile"], r["engine"], int(r["budget"])].append(r)
        for case in sorted({k[0] for k in groups}):
            for engine in NAMES:
                yield dict(host=host, case=case, engine=engine, **step(groups, case, engine))


def save(path, rows, checking):
    output = io.StringIO()
    writer = csv.DictWriter(output, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    if checking:
        require(path.read_bytes() == output.getvalue().encode(), path.name + " differs")
    else:
        path.write_bytes(output.getvalue().encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    require(sha256(DRIVER.read_bytes()).hexdigest() == DRIVER_SHA, "different driver comparison")
    inputs = {host: ROOT / host / "pinned.csv" for host in HOSTS}
    inputs["guest"] = DRIVER
    rows = list(study(inputs))
    original = [r for r in rows if r["host"] in HOSTS]
    guest = [r for r in rows if r["host"] == "guest"]
    comparisons = list(steps(inputs))
    require((len(original), len(guest), len(comparisons)) == (189, 63, 84), "incomplete comparison")
    save(HERE/"scaling.csv", original, args.check)
    save(HERE/"driver.csv", guest, args.check)
    save(HERE/"steps.csv", comparisons, args.check)
    print("Verified 189 original and 63 driver settings from 1512 affinity runs and 84 width comparisons")


if __name__ == "__main__":
    main()
