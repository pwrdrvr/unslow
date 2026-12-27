"""Short ptrace replays. Record counts alone, never timings from these processes."""

import argparse
import csv
from pathlib import Path
import tempfile
from unittest.mock import patch

import run

NAMES = (
    "epoll_wait",
    "epoll_pwait",
    "epoll_pwait2",
    "epoll_ctl",
    "futex",
    "sched_yield",
    "read",
    "write",
    "writev",
    "readv",
    "sendmsg",
    "recvmsg",
    "sendto",
    "recvfrom",
)
IDENTITY = ("application", "case", "endpoint", "engine", "jobs", "warm", "lanes")


def counts(text):
    calls = {name: 0 for name in NAMES}
    found = set()
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[-1] not in calls:
            continue
        name = fields[-1]
        run.require(name not in found and len(fields) in (5, 6), line)
        found.add(name)
        calls[name] = int(fields[3])
    run.require(bool(found) and "total" in text, "incomplete strace summary")
    return calls


def scenarios():
    for base in run.plan("pool", 1):
        if (base["server"], base["client"]) != run.ARMS[0]:
            continue
        for endpoint in ("server", "client"):
            for engine in ("tokio", "unslow", "tokio-sharded", "unslow-sharded"):
                yield endpoint, engine, {**base, endpoint: engine, "jobs": 512}


def collect(binary):
    identity = run.sha(binary)
    original = run.bound
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "trace"
        for endpoint, engine, spec in scenarios():

            def traced(mask, cmd):
                role = "call" if endpoint == "client" else "serve"
                if cmd[3] == role and cmd[4] != "prices":
                    cmd = [
                        "strace",
                        "-f",
                        "-qq",
                        "-c",
                        "-e",
                        "trace=" + ",".join(NAMES),
                        "-o",
                        path,
                        *cmd,
                    ]
                return original(mask, cmd)

            with patch.object(run, "bound", traced):
                row = run.launch(binary, None, Path(root), spec)
            run.validate(row, spec)
            result = counts(path.read_text())
            path.unlink()
            yield {
                **dict(
                    zip(
                        IDENTITY,
                        (
                            identity,
                            spec["case"],
                            endpoint,
                            engine,
                            spec["jobs"],
                            row["load"]["warm"],
                            spec["lanes"],
                        ),
                        strict=True,
                    )
                ),
                **result,
            }
    run.require(identity == run.sha(binary), "binary changed")


def check(path, identity):
    with path.open() as stream:
        reader = csv.DictReader(stream)
        run.require(reader.fieldnames == [*IDENTITY, *NAMES], "syscall fields")
        for row, (endpoint, engine, spec) in zip(reader, scenarios(), strict=True):
            expected = (
                identity,
                spec["case"],
                endpoint,
                engine,
                spec["jobs"],
                8 * spec["lanes"],
                spec["lanes"],
            )
            run.require(
                tuple(row[k] for k in IDENTITY) == tuple(map(str, expected)), "syscall grid"
            )
            run.require(
                all(int(row[k]) >= 0 for k in NAMES) and int(row["epoll_ctl"]) > 0, "syscall counts"
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path, default=run.BIN)
    args = p.parse_args()
    with args.out.open("x") as out:
        writer = csv.DictWriter(out, fieldnames=(*IDENTITY, *NAMES), lineterminator="\n")
        writer.writeheader()
        writer.writerows(collect(args.binary.resolve()))
    check(args.out, run.sha(args.binary))
