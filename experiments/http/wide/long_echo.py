"""Same release, layout and oha arguments as oha32 echo with 16 times as many exchanges."""

import json
from pathlib import Path
import tempfile

import orders
from wide import plan, runner

SEEDS = (261227323, 261227324)


def cases():
    for seed in SEEDS:
        for block in range(8):
            for pos, arm in enumerate(orders.order("TU", seed, block, "long-echo")):
                yield dict(
                    seed=seed,
                    stage="traffic",
                    panel="oha32",
                    case="echo",
                    block=block,
                    position=pos,
                    arm=arm,
                    smoke=False,
                    server=plan.ENGINES[arm],
                    client="oha",
                    route="echo",
                    size=65536,
                    lanes=128,
                    jobs=131072,
                    qps=0,
                )


def collect(path):
    meta = plan.machine()
    binaries = runner.identities("traffic", meta["arch"])
    with path.open("x") as out, tempfile.TemporaryDirectory() as temp:
        for spec in cases():
            sample = runner.measure(spec, meta["cores"], Path(temp))
            row = dict(sample, spec=spec, machine=meta, binaries=binaries)
            runner.validate(row, spec)
            out.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
            out.flush()
    if runner.identities("traffic", meta["arch"]) != binaries:
        raise ValueError("changed binaries")


if __name__ == "__main__":
    import sys

    collect(Path(sys.argv[1]))
