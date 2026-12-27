"""Hold job count high while crossing placement with runtime in two applications."""

import json
from pathlib import Path
import tempfile

import orders
from wide import plan, runner

SEEDS = (261227325, 261227326)
PANELS = {"oha32": "echo", "split": "fork"}


def cases():
    for seed in SEEDS:
        for block in range(8):
            for panel in orders.shuffle(PANELS, seed, block, "panels"):
                route = PANELS[panel]
                for pos, arm in enumerate(orders.order(plan.ENGINES, seed, block, panel, route)):
                    yield dict(
                        seed=seed,
                        stage="traffic" if route == "echo" else "server",
                        panel=panel,
                        case=route,
                        block=block,
                        position=pos,
                        arm=arm,
                        smoke=False,
                        server=plan.ENGINES[arm],
                        client="oha" if route == "echo" else "tokio",
                        route=route,
                        size=65536 if route == "echo" else 0,
                        lanes=128,
                        jobs=65536 if route == "echo" else 131072,
                        qps=0,
                    )


def collect(path):
    meta = plan.machine()
    programs = {stage: runner.identities(stage, meta["arch"]) for stage in ("traffic", "server")}
    with path.open("x") as out, tempfile.TemporaryDirectory() as temp:
        for spec in cases():
            row = dict(
                runner.measure(spec, meta["cores"], Path(temp)),
                spec=spec,
                machine=meta,
                binaries=programs[spec["stage"]],
            )
            runner.validate(row, spec)
            out.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            out.flush()
    if any(runner.identities(stage, meta["arch"]) != v for stage, v in programs.items()):
        raise ValueError("changed binaries")


if __name__ == "__main__":
    import sys

    collect(Path(sys.argv[1]))
