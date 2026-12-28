"""Offline replay of published HTTP evidence. No compiler, guest, or network needed."""

from collections import Counter
from contextlib import redirect_stdout
import gzip
import io
import json
from pathlib import Path
import re
import unittest

import calls
import explore
import keepalive
import report
import run
import screen
from oha import clients
from proxy import long, matrix, reuse
from wide import (
    alternatives,
    audit,
    bulk,
    client,
    confirm,
    effects,
    figure,
    holdout,
    plan,
    proxy_width,
    replay,
    replication,
    service,
    transfers,
    upstream,
    width,
)

HERE = Path(__file__).resolve().parent
WIDE = HERE / "wide/results"
PRIMARY = "e029518d8f89557900b53c15a6072296b0154fb4"
LAYOUTS = "9d0eb763ea58a758ff4e1f5682ee09c1b5129f11"
PROXY = "ac8f5c404ffdd0627b7588e475ffd475f745f448"
CLIENTS = "2ca94cae7f5a418a63da179fd5fbe77f2317fa9a"
TRANSFERS = "f94fd2eb1210f30359590a90068782161341d2c9"
SERVICE = "09947706ae83c5ac2abce1e4ee9b9361e810a680"
BULK = "b227f9470bb598b96cc34e278e77218974b47b9e"


def small():
    first = HERE / "results"
    next_build = first / "placement"
    screen.verify(first, run.PRIMARY, 8, True)
    screen.verify(next_build, keepalive.PLACEMENT, 8, True)
    calls.check(
        next_build / "calls.csv",
        report.read_panel(next_build, "web4")[0]["binaries"]["application"],
    )
    clients.compare(HERE / "oha/results", 8, True)
    keepalive.audit(True)
    matrix.replay(HERE / "proxy/results", True)
    for study in (reuse, long):
        study.verify(HERE / "proxy/connections", True)


def primary(folder, proxy):
    stages = None if proxy else ["server", "traffic", "jobs", "client"]
    replay.persist(folder, True, stages)
    effects.save(folder, True, stages)
    confirm.output(folder, True)
    audit.save(folder, list(audit.primary(folder, proxy)), True)


def layout(folder):
    for placement in (True, False):
        width.output(folder, placement, True)
    figure.generate(folder, True)
    replay.persist(folder, True, ["proxy"])
    upstream.replay(folder, True)
    proxy_width.replay(folder, True, True)
    rows = list(audit.followup(folder, ("width", "placement", "proxy", "upstream")))
    audit.save(folder, rows, True, "followup-")


def actual(folder):
    client.replay(folder, True)
    rows = client.read(folder)
    client.verify_preflight(folder, rows)
    audit.save(folder, rows, True, "followup-")


def machine(folder, revision, arch, cores):
    text = (folder / "machine.txt").read_text()
    run.require(text.splitlines()[0] == revision, "source revision")
    topo = plan.parse_topology(
        "\n".join(line for line in text.splitlines() if re.fullmatch(r"[0-9]+,[0-9]+,[0-9]+", line))
    )
    plan.layout(topo)
    run.require(len(topo) == cores and "host: " + arch + "-unknown-linux-gnu" in text, "topology")
    return dict(arch=arch, cores=topo)


def placement(row):
    """Compare actual client and listener affinity, not their worker counts."""
    if "pooled" in row:
        client, listener = set(row["client"]), set(row["mask"])
    else:
        client, listener = (set(row["masks"][role]) for role in ("client", "server"))
    run.require(client and listener, "empty affinity mask")
    if client & listener:
        return "overlap"
    if "machine" not in row:
        return "disjoint_logical"
    if any(
        client.intersection(core) and listener.intersection(core)
        for core in row["machine"]["cores"]
    ):
        return "shared_core"
    return "disjoint_cores"


def inventory(root, expected_files, expected=None):
    counts = Counter()
    paths = sorted(p for p in root.rglob("*.gz") if p.name.endswith((".jsonl.gz", ".rows.gz")))
    run.require(len(paths) == expected_files, f"unexpected archive inventory at {root.name}")
    for path in paths:
        counts["files"] += 1
        with gzip.open(path, "rt") as stream:
            for line in stream:
                row = json.loads(line)
                if expected is not None:
                    run.require(row["machine"] == expected, "machine differs in " + path.name)
                if "measurement" in row:
                    counts["non_http"] += 1
                    continue
                client = row["load"]
                proxy = "pooled" in row
                counts["loopback_" + placement(row)] += 1
                counts["trials"] += 1
                counts["replies"] += client["jobs"]
                counts["warmups"] += client["warm"]
                if proxy:
                    counts["proxy"] += 1
                    counts["proxy_replies"] += client["jobs"]
                    counts["proxy_lanes"] += row["lanes"]
                    counts["origin_sockets"] += row["catalog"]["connections"]
                else:
                    web = row["web"]
                    counts["direct"] += 1
                    counts["direct_replies"] += client["jobs"]
                    run.require(web["connections"] == row["spec"]["lanes"], "direct sockets")
                    counts["direct_sockets"] += web["connections"]
                    if "at_most_one_call" in web:
                        counts["with_ranges"] += web["connections"]
                        counts["at_most_one"] += web["at_most_one_call"]
                    if row["catalog"]:
                        counts["price_sockets"] += row["catalog"]["connections"]
    return counts


def main():
    with redirect_stdout(io.StringIO()):
        tests = unittest.defaultTestLoader.discover(str(HERE))
        run.require(unittest.TextTestRunner(verbosity=0).run(tests).wasSuccessful(), "test failure")
    results = Counter()
    with redirect_stdout(io.StringIO()):
        small()
    for folder, n in (
        ("results", 13),
        ("oha/results", 3),
        ("proxy/results", 2),
        ("proxy/connections", 4),
    ):
        results.update(inventory(HERE / folder, n))
    print("Eight-vCPU studies verified")
    wide_trials = 0
    for name, revision, arch, cores, files in (
        ("intel", PRIMARY, "x86_64", 16, 9),
        ("amd", PRIMARY, "x86_64", 32, 11),
        ("arm", PRIMARY, "aarch64", 32, 11),
        ("intel-followup", LAYOUTS, "x86_64", 16, 5),
        ("intel-proxy", PROXY, "x86_64", 16, 1),
        ("intel-clients", CLIENTS, "x86_64", 16, 2),
        ("intel-transfers", TRANSFERS, "x86_64", 16, 2),
        ("arm-transfers", TRANSFERS, "aarch64", 32, 3),
        ("intel-service", SERVICE, "x86_64", 16, 2),
        ("intel-bulk", BULK, "x86_64", 16, 2),
    ):
        folder = WIDE / name
        with redirect_stdout(io.StringIO()):
            if revision == PRIMARY:
                primary(folder, name != "intel")
            elif revision == PROXY:
                proxy_width.replay(folder, True)
                audit.save(folder, list(audit.followup(folder, ["proxy-width"])), True, "followup-")
            elif revision == CLIENTS:
                actual(folder)
            elif revision == TRANSFERS:
                transfers.output(folder, True)
                if name == "arm-transfers":
                    upstream.replay(folder, True)
                    proxy_width.replay(folder, True, True)
                    audit.save(
                        folder,
                        list(audit.followup(folder, ["upstream"])),
                        True,
                        "followup-",
                    )
                    with gzip.open(folder / "upstream.jsonl.gz", "rt") as f:
                        peer = json.loads(next(f))["binaries"]["peer"]
                    with gzip.open(folder / f"transfers-{transfers.SEEDS[0]}.jsonl.gz", "rt") as f:
                        app = json.loads(next(f))["binaries"]["application"]
                    run.require(peer == app, "proxy and transfer applications differ")
            elif revision == BULK:
                bulk.output(folder, True)
            elif revision == SERVICE:
                service.output(folder, True)
            else:
                layout(folder)
        counts = inventory(folder, files, machine(folder, revision, arch, cores))
        print(name, counts["trials"], "HTTP trials,", counts["replies"], "measured replies")
        wide_trials += counts["trials"]
        results.update(counts)
    print(len(holdout.save(WIDE, True)), "held-out comparisons verified")
    page = explore.compile_data()
    run.require(len(page["items"]) * 32 == wide_trials, "HTTP launch count on offline page")
    replication.save(page, True)
    alternatives.summarize(alternatives.save(True))
    explore.verify(explore.render(page))
    print(len(page["items"]), "offline settings verified")
    print("All archived HTTP clients ran on the same guest as the server or proxy.")
    print("Verified archive counts")
    for name, count in sorted(results.items()):
        print(f"{name:20} {count:>12,}")


if __name__ == "__main__":
    main()
