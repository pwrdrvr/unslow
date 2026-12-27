"""Fixed, independently seeded 32-vCPU schedules. Generate before starting any service."""

import itertools
import os
import platform
import subprocess
from collections import defaultdict

import orders
from run import CASES, OHA_SHA, require

SEEDS = (261227321, 261227322)
ENGINES = {"T": "tokio", "U": "unslow", "S": "tokio-sharded", "H": "unslow-sharded"}
ROOT = {"T": "tokio", "U": "unslow1", "R": "unslow4"}
OHA = {
    "x86_64": OHA_SHA,
    "aarch64": "0a23f7f976e34cf62dfcd54cff91baf17dd1c917b6c5eb5eec34ba78118e92b9",
}
# Cluster trials with a common layout. Randomize the block's case sequence as well
# as engine order. Each case keeps the same number of trials and body counts.
CASES32 = ("echo", "upload", "download", "quote", "fork")
PANELS = {
    "server": {"split": CASES32, "shared": CASES32},
    "traffic": {
        "repeat4": ("echo", "upload", "quote", "fork"),
        "oha32": CASES32,
        "pace32": ("echo", "upload"),
    },
    "client": {"client32": ("echo", "large", "upload", "download", "quote", "fork")},
    "proxy": {"proxy1": ("20",), "proxy8": ("20",), "proxy32": ("20", "128")},
    "jobs": {"jobs32": ("chain", "compute", "fanout", "yield", "skew", "inject", "echo")},
}


def parse_topology(description):
    groups = defaultdict(list)
    for line in description.splitlines():
        if not line or line.startswith("#"):
            continue
        cpu, core, socket = map(int, line.split(","))
        groups[socket, core].append(cpu)
    return sorted(sorted(g) for g in groups.values())


def layout(groups):
    require(
        len(groups) in (16, 32) and all(len(g) * len(groups) == 32 for g in groups), "core count"
    )
    require(groups == sorted(sorted(g) for g in groups), "core order")
    flat = [c for g in groups for c in g]
    require(sorted(flat) == list(range(32)), "allowed CPUs")
    first = [g[0] for g in groups]
    split = {"server": flat[:16], "client": flat[16:28], "prices": flat[28:]}
    return {
        "repeat4": {"server": first[:4], "client": first[4:7], "prices": first[7:8]},
        "split": split,
        "shared": dict(split, server=flat),
        "client32": dict(split, client=flat),
        **{
            "proxy" + str(n): {
                "server": first[:n] if n < 32 else flat,
                "client": flat[16:24],
                "prices": flat[24:],
            }
            for n in (1, 8, 32)
        },
        "jobs32": {"all": flat},
    }


def machine():
    require(os.sched_getaffinity(0) == set(range(32)), "reserve all 32 CPUs")
    text = subprocess.check_output(["lscpu", "--parse=CPU,CORE,SOCKET"], text=True)
    groups = parse_topology(text)
    layout(groups)
    arch = platform.machine()
    require(arch in OHA, "architecture")
    return dict(cores=groups, arch=arch)


def masks(groups, panel):
    return layout(groups)["shared" if panel in ("oha32", "pace32") else panel]


def arms(panel):
    if panel == "jobs32":
        return list(ROOT)
    if panel in ("repeat4", "pace32"):
        return ["T", "U"]
    return list(ENGINES)


def blocks(stage):
    return 6 if stage == "jobs" else 8


def cases(stage, seed, smoke=False):
    require(seed in SEEDS, "unknown seed")
    panel_cases = [(p, c) for p, cs in PANELS[stage].items() for c in cs]
    for block in range(1 if smoke else blocks(stage)):
        for p, c in orders.shuffle(panel_cases, seed, stage, block, "cases"):
            if stage == "jobs":
                # Each of the six permutations exactly once in random order.
                sequence = orders.shuffle(itertools.permutations(arms(p)), seed, p, c, "engines")[
                    block
                ]
            else:
                sequence = orders.order(arms(p), seed, block, p, c)
            for pos, label in enumerate(sequence):
                spec = dict(
                    seed=seed,
                    stage=stage,
                    panel=p,
                    case=c,
                    block=block,
                    position=pos,
                    arm=label,
                    smoke=smoke,
                )
                if stage == "proxy":
                    lanes = int(c)
                    spec.update(
                        width=int(p[5:]),
                        lanes=lanes,
                        jobs=lanes * 4 if smoke else (20000 if lanes == 20 else 32768),
                    )
                elif stage == "jobs":
                    spec.update(engine=ROOT[label], budget=32)
                else:
                    route, size, jobs, normal = CASES[c]
                    lanes = normal if p == "repeat4" else (32 if c == "large" else 128)
                    server, client = ENGINES[label], "oha" if stage == "traffic" else "tokio"
                    if p == "client32":
                        server, client = client, server
                    spec.update(
                        route=route,
                        size=size,
                        lanes=lanes,
                        jobs=lanes * 4 if smoke else (16384 if p == "pace32" else jobs),
                        qps=25000 if p == "pace32" else 0,
                        server=server,
                        client=client,
                    )
                yield spec
