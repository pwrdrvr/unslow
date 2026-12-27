"""Build the offline 32-vCPU HTTP explorer using only validated public launches."""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median
import zipfile

import report
from run import require
import screen
from wide import (
    bulk,
    client,
    confirm,
    plan,
    placement,
    proxy_width,
    replay,
    runner,
    service,
    transfers,
    upstream,
    width,
)

ROOT = Path(__file__).resolve().parent
WIDE = ROOT / "wide/results"
FILE = "unslow-http.html"
ARCHIVE = WIDE / "unslow-http.zip"
HOSTS = {"intel": "Intel", "amd": "AMD", "arm": "Graviton3"}
SAME_WORK = (
    "folder",
    "study",
    "panel",
    "case",
    "key",
    "endpoint",
    "generator",
    "jobs",
    "warm",
    "lanes",
    "server",
    "load",
    "third",
)
METRICS = screen.FIELDS + (
    "p50_us",
    "max_us",
    "web_cpu_ns",
    "load_cpu_ns",
    "catalog_cpu_ns",
    "user_ns",
    "sys_ns",
    "switches",
    "elapsed_ms",
    "process_ms",
    "web_user_ns",
    "web_sys_ns",
    "web_switches",
    "load_user_ns",
    "load_sys_ns",
    "load_switches",
    "catalog_user_ns",
    "catalog_sys_ns",
    "catalog_switches",
)
TRACES = METRICS + (
    "accepted",
    "opens",
    "min_calls",
    "max_calls",
    "one",
    "price_sockets",
    "position",
    "steal",
)


def datasets():
    """Keep independent collections apart, even on the same instance type."""
    for host in HOSTS:
        primary = WIDE / host
        yield primary, "Long echo", confirm.grouping(confirm.verify(primary))
        for seed in plan.SEEDS:
            for stage in ("server", "traffic", "client", "proxy"):
                if host == "intel" and stage == "proxy":
                    folder = WIDE / "intel-followup"
                else:
                    folder = primary
                with gzip.open(folder / f"{stage}-{seed}.jsonl.gz", "rt") as stream:
                    yield folder, "Initial", replay.grouped(runner.read(stream, stage, seed))
        folder = WIDE / f"{host}-transfers"
        if folder.exists():
            yield folder, "Transfer widths", transfers.grouped(transfers.read(folder))
        folder = WIDE / f"{host}-bulk"
        if folder.exists():
            yield folder, "8 GiB streams", bulk.grouped(bulk.read(folder))
        folder = WIDE / f"{host}-service"
        if folder.exists():
            yield folder, "Basket load", service.grouped(service.read(folder))
    folder = WIDE / "intel-followup"
    for name, label, study in [
        ("width", "Server widths", width),
        ("placement", "Server placement", placement),
    ]:
        with gzip.open(folder / (name + ".jsonl.gz"), "rt") as stream:
            yield folder, label, width.grouped(width.read(stream, study.cases()))
    for folder in [WIDE / "intel-followup", *sorted(WIDE.glob("*-transfers"))]:
        path = folder / "upstream.jsonl.gz"
        if path.exists():
            yield folder, "Upstream keys", upstream.grouped(upstream.read(path, upstream.cases()))
    folder = WIDE / "intel-proxy"
    yield (
        folder,
        "Proxy widths",
        proxy_width.grouped(upstream.read(folder / "proxy-width.jsonl.gz", proxy_width.cases())),
    )
    folder = WIDE / "intel-clients"
    yield folder, "Client builds", client.groups(client.read(folder))


def trace(r):
    m = report.costs(r)
    # Sum integer counts before normalizing to keep output stable across Python versions.
    parts = [r["web"], r["load"]["costs"]]
    if r["catalog"]:
        parts.append(r["catalog"])
    for dest, src, scale in (
        ("user_ns", "user_us", 1000),
        ("sys_ns", "sys_us", 1000),
        ("switches", "switches", 1),
    ):
        m[dest] = sum(part[src] for part in parts) * scale / r["load"]["jobs"]
    m["elapsed_ms"] = r["load"]["elapsed_ns"] / 1e6
    if "process_ns" in r["load"]:
        m["process_ms"] = r["load"]["process_ns"] / 1e6
    proxy = r["spec"].get("stage") == "proxy"
    endpoint = r["catalog"] if proxy else r["web"]
    m.update(
        accepted=endpoint["connections"],
        opens=r["web"].get("timed_opens"),
        min_calls=endpoint.get("min_calls"),
        max_calls=endpoint.get("max_calls"),
        one=endpoint.get("at_most_one_call"),
        position=r["spec"]["position"] + 1,
        steal=r["steal"],
    )
    if r["catalog"] and not proxy:
        m["price_sockets"] = r["catalog"]["connections"]
    return m


def compact(v):
    return round(v, 6) if isinstance(v, float) else v


def summarize(pairs):
    require(len(pairs) == 8, "expected eight complete blocks")
    for i, (a, b) in enumerate(pairs):
        for k in ("seed", "panel", "case", "jobs", "lanes", "block"):
            require(a["spec"][k] == b["spec"][k], "mismatched " + k)
        require(a["spec"]["block"] == i and a["machine"] == b["machine"], "launch order or machine")
    capped = pairs[0][0]["spec"].get("qps", 0) > 0
    sides = [[trace(a), trace(b)] for a, b in pairs]
    bands = [screen.compare([p]) for p in sides]

    def outcome(part):
        return "paced" if capped else screen.verdict(screen.compare(part))

    medians = [
        {k: median(t[k] for t in arm) for k in METRICS if k in arm[0]}
        for arm in zip(*sides, strict=True)
    ]
    return dict(
        seed=pairs[0][0]["spec"]["seed"],
        result=outcome(sides),
        blockWins=None if capped else sum(outcome([p]) == "win" for p in sides),
        stable=None
        if capped
        else sum(outcome(sides[:i] + sides[i + 1 :]) == "win" for i in range(8)),
        directions=sum(c < 1 and rate > 1 and p99 < 1 for c, rate, p99, _ in bands)
        if not capped
        else None,
        # Use full precision for cross-configuration comparisons.
        med=[[t[k] if k in screen.FIELDS else compact(t.get(k)) for k in METRICS] for t in medians],
        changes=[round((r - 1) * 100, 5) for r in screen.compare(sides)],
        blockChanges=[[round((r - 1) * 100, 5) for r in b] for b in bands],
        blocks=[[[compact(t.get(k)) for k in TRACES] for t in part] for part in sides],
    )


def describe(folder, label, a, b, row):
    spec = row["spec"]
    panel = spec["panel"]
    proxy = spec.get("stage") == "proxy"
    client = panel in ("client32", "actual32")
    masks = plan.masks(row["machine"]["cores"], panel) if proxy else row["masks"]
    n = (
        spec.get("width")
        if proxy
        else spec.get("workers", len(masks["client" if client else "server"]))
    )
    route = "proxy" if proxy else "large" if spec["case"] == "large" else spec["route"]
    return dict(
        host=folder.name.split("-")[0],
        folder=folder.name,
        study=label,
        route=route,
        case=spec["case"],
        panel=panel,
        stock=a,
        unslow=b,
        workers=n,
        jobs=spec["jobs"],
        warm=row["load"]["warm"],
        lanes=spec["lanes"],
        key=row["web"].get("policy", "shared") if proxy else None,
        server=len(row["mask"]) if proxy else len(masks["server"]),
        load=len(masks["client"]),
        third=len(masks["prices"]) if row["catalog"] else 0,
        demand=spec.get("qps", 0),
        endpoint="proxy" if proxy else "client" if client else "server",
        generator="Hyper" if proxy or spec.get("client") != "oha" else "oha",
        layout="loops" if a == "S" else "pool",
    )


def compare_options(entries):
    """Show all measured stock configurations facing the selected Unslow setup."""
    groups = defaultdict(list)
    for item in entries:
        if not item["demand"]:
            groups[tuple(item[k] for k in SAME_WORK)].append(item)
    for options in groups.values():
        if len(options) < 2:
            continue
        require(len({x["stock"] for x in options}) == len(options), "repeated control")
        for x in options:
            x["options"] = []
            for y in sorted(
                options, key=lambda q: (q["workers"], q["layout"] == "loops", q["stock"])
            ):
                scores = []
                for base, after in zip(y["runs"], x["runs"], strict=True):
                    require(base["seed"] == after["seed"], "mismatched order")
                    ratios = [
                        after["med"][1][i] / base["med"][0][i] for i in range(len(screen.FIELDS))
                    ]
                    scores.append(
                        dict(
                            result=screen.verdict(ratios),
                            changes=[round((r - 1) * 100, 5) for r in ratios],
                        )
                    )
                x["options"].append(dict(stock=y["stock"], workers=y["workers"], scores=scores))


def compile_data():
    # Every launch in every 32-vCPU HTTP archive occurs exactly once. Omit
    # cross-layout and cross-width contrasts that would reuse a process.
    groups = defaultdict(list)
    seen = set()
    for folder, label, comparisons in datasets():
        for (_, _, a, b), pairs in comparisons.items():
            if a[0] + b[0] not in ("TU", "SH") or a[1:] != b[1:]:
                continue
            info = describe(folder, label, a, b, pairs[0][0])
            for pair in pairs:
                for r in pair:
                    s = r["spec"]
                    uid = (
                        folder.name,
                        s["seed"],
                        s["panel"],
                        s["case"],
                        s.get("policy"),
                        s["block"],
                        s["position"],
                    )
                    require(uid not in seen, "launch used twice")
                    seen.add(uid)
                    require(describe(folder, label, a, b, r) == info, "mismatched study conditions")
                    target = r["catalog" if info["endpoint"] == "proxy" else "web"]
                    require(target["calls"] == info["jobs"] + info["warm"], "connection work")
                    if info["endpoint"] != "proxy":
                        require(target["connections"] == info["lanes"], "unexpected accepts")
            groups[tuple(info.items())].append(summarize(pairs))
    entries = []
    for key, readings in groups.items():
        require(
            len(readings) == 2 and readings[0]["seed"] != readings[1]["seed"], "two distinct seeds"
        )
        entries.append(dict(**dict(key), runs=sorted(readings, key=lambda r: r["seed"])))
    require(len(seen) == 32 * len(entries), "two sets of eight pairs per setting")
    compare_options(entries)
    return dict(fields=list(TRACES), items=entries)


def render(data):
    template = (ROOT / "explore.html.in").read_text(encoding="utf-8")
    require(template.count("__RESULTS__") == 1, "result slot")
    text = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return template.replace("__RESULTS__", text).encode()


def verify(body):
    with zipfile.ZipFile(ARCHIVE) as z:
        require(
            z.namelist() == [FILE] and z.read(FILE) == body, "offline comparison archive differs"
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--archive", action="store_true", help="rebuild the distributable ZIP")
    mode.add_argument(
        "--check", action="store_true", help="check the archived page without writing"
    )
    args = p.parse_args()
    data = compile_data()
    body = render(data)
    if args.check:
        verify(body)
    else:
        path = ROOT / "target" / FILE
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body)
        if args.archive:
            with zipfile.ZipFile(ARCHIVE, "w") as z:
                z.writestr(
                    zipfile.ZipInfo(FILE), body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                )
            verify(body)
        print(path)
    print(len(data["items"]), "two-seed comparisons")


if __name__ == "__main__":
    main()
