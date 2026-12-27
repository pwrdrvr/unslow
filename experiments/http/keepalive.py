"""Replay the direct sockets already measured before adding per-connection counters."""

import argparse
from collections import defaultdict
import gzip
from pathlib import Path

import report
import run
from oha import clients
from proxy import matrix
from wide import runner, plan, confirm

ROOT = Path(__file__).resolve().parent
PLACEMENT = ("caller", "oha", *run.PLACEMENT)


def original():
    for path, panels in (("results", run.PRIMARY), ("results/placement", PLACEMENT)):
        for panel in panels:
            yield path, panel, report.read_panel(ROOT / path, panel)
    for name in clients.MODES:
        yield "oha/results", name, clients.read(ROOT / "oha/results", name, 8)
    path = "wide/results/intel"
    for seed in plan.SEEDS:
        for stage in ("server", "traffic", "client"):
            with gzip.open(ROOT / path / f"{stage}-{seed}.jsonl.gz", "rt") as stream:
                yield path, f"{stage}-{seed}", runner.read(stream, stage, seed)
    yield path, "long", confirm.verify(ROOT / path)


def direct(path, panel, rows):
    groups = defaultdict(list)
    for row in rows:
        s = row["spec"]
        role = "rebuilt" if "variant" in s else ("release" if s["client"] == "oha" else "hyper")
        run.require(row["web"]["connections"] == s["lanes"], "unmatched HTTP sockets")
        run.require(row["web"]["calls"] == row["load"]["jobs"] + row["load"]["warm"], "calls")
        if row["catalog"] is not None:
            run.require(row["catalog"]["connections"] == s["lanes"], "unmatched price sockets")
        groups[role].append(row)
    for role, block in sorted(groups.items()):
        yield dict(
            archive=path,
            panel=panel,
            client=role,
            trials=len(block),
            measured=sum(r["load"]["jobs"] for r in block),
            warm=sum(r["load"]["warm"] for r in block),
            lanes=sum(r["spec"]["lanes"] for r in block),
            accepted=sum(r["web"]["connections"] for r in block),
            min_calls_per_accept=min(r["web"]["calls"] / r["web"]["connections"] for r in block),
            price_trials=sum(r["catalog"] is not None for r in block),
            price_accepted=sum(r["catalog"]["connections"] for r in block if r["catalog"]),
        )


def upstream(rows):
    index = defaultdict(list)
    for r in rows:
        s = r["spec"]
        index[s["width"], s["arm"]].append(r)
    for (n, arm), part in sorted(index.items()):
        counts = [r["catalog"]["connections"] for r in part]
        yield dict(
            width=n,
            arm=arm,
            trials=len(part),
            client_sockets=sum(r["lanes"] for r in part),
            origin_calls=sum(r["catalog"]["calls"] for r in part),
            origin_accepts=sum(counts),
            minimum=min(counts),
            maximum=max(counts),
        )


def audit(check):
    direct_rows = [m for path, panel, rows in original() for m in direct(path, panel, rows)]
    proxy = list(upstream(matrix.read(ROOT / "proxy/results")))
    for name, groups in (("direct", direct_rows), ("upstream", proxy)):
        body = report.table(groups)
        file = ROOT / ("connections-" + name + ".csv")
        if check:
            run.require(file.read_bytes() == body.encode(), "socket count audit changed")
        else:
            with file.open("x") as out:
                out.write(body)
        print(
            name,
            {
                key: sum(r[key] for r in groups)
                for key in groups[0]
                if key
                in (
                    "trials",
                    "measured",
                    "warm",
                    "lanes",
                    "accepted",
                    "price_trials",
                    "price_accepted",
                    "origin_calls",
                    "origin_accepts",
                )
            },
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    audit(p.parse_args().check)
