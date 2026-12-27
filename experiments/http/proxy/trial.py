"""Drive a real Pingora reverse proxy with checked keep-alive exchanges."""

import contextlib
import json
from pathlib import Path
import select
import signal
import socket
import subprocess
import tempfile
import time

import run

OUT = Path(__file__).resolve().parents[1] / "target/proxy"


def receive(p, word=None):
    if word:
        p.stdin.write((word + "\n").encode())
    run.require(select.select([p.stdout], [], [], 30)[0], "proxy barrier timed out")
    response = p.stdout.readline().decode().strip()
    run.require(response, ("proxy exited", p.poll()))
    return response.split()


@contextlib.contextmanager
def relay(binary, mask, pool, upstream, policy=None, *, workers=None):
    with socket.socket() as tmp:
        tmp.bind(("127.0.0.1", 0))
        port = tmp.getsockname()[1]
    workers = len(mask) if workers is None else workers
    run.require(1 <= workers <= len(mask), "proxy worker count")
    cmd = run.bound(mask, [binary, workers, str(pool).lower(), port, upstream])
    if policy:
        cmd.append(policy)
    with tempfile.TemporaryDirectory() as temp:
        with subprocess.Popen(
            cmd, cwd=temp, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
        ) as p:
            try:
                deadline = time.monotonic() + 10
                while True:
                    run.require(p.poll() is None, "proxy exited before bind")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=1):
                            pass
                        break
                    except ConnectionRefusedError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.01)
                yield p, port
                p.send_signal(signal.SIGTERM)
                run.require(p.wait(timeout=15) == 0, ("proxy exit", p.returncode))
            finally:
                if p.poll() is None:
                    p.kill()


def trial(engine, pool, mask, client, origin, jobs, lanes=20, *, policy=None, workers=None):
    size = 256
    binary = OUT / ("proxy-" + engine)
    workers = len(mask) if workers is None else workers
    with contextlib.ExitStack() as stack:
        up = run.Endpoint(stack, run.BIN, origin, "tokio", "serve", "download", size)
        upstream = up.read()["port"]
        with relay(binary, mask, pool, upstream, policy, workers=workers) as (p, port):
            c = run.Endpoint(
                stack, run.BIN, client, "tokio", "call", "download", size, port, lanes, jobs
            )
            warm = c.read()["warm"]
            info = receive(p)
            run.require(info[0] == "engine" and len(info) == 4, info)
            expected = "tokio" if engine == "T" else "unslow"
            run.require(info[1].split("::")[0] == expected, info)
            run.require(
                info[2:] == (["MultiThread", str(workers)] if pool else ["CurrentThread", "1"]),
                info,
            )
            up.begin()
            run.require(receive(p, "start") == ["started"], "start barrier")
            t0, s0 = run.ticks()
            load = dict(c.read("start"), warm=warm)
            t1, s1 = run.ticks()
            usage = receive(p, "stop")
            run.require(usage[0] == "usage" and len(usage) in ((7,) if policy else (5, 7)), usage)
            stats = dict(
                zip(
                    ("user_us", "sys_us", "voluntary", "involuntary"),
                    map(int, usage[1:5]),
                    strict=True,
                )
            )
            stats["switches"] = stats["voluntary"] + stats["involuntary"]
            if len(usage) == 7:
                stats.update(
                    warm_opens=int(usage[5]), timed_opens=int(usage[6]), policy=policy or "shared"
                )
            catalog = up.read("stop")
            load.update(c.finish())
        catalog.update(up.finish())
        result = dict(
            engine=engine,
            pooled=pool,
            mask=mask,
            client=client,
            origin=origin,
            identity=info,
            jobs=jobs,
            lanes=lanes,
            load=load,
            web=stats,
            catalog=catalog,
            ticks=t1 - t0,
            steal=s1 - s0,
        )
        validate(result)
        return result


def validate(r):
    jobs = r["jobs"]
    load = r["load"]
    run.require(load["jobs"] == jobs and load["warm"] == r["lanes"] * 8, "count")
    run.require(
        load["ids"] == jobs * (jobs - 1) // 2
        and load["sent"] == 0
        and load["received"] == jobs * 256,
        "body",
    )
    run.require(
        r["catalog"]["calls"] == jobs + load["warm"] and r["catalog"]["connections"] > 0, "origin"
    )
    run.socket_counts(r["catalog"])
    web = r["web"]
    if "policy" in web:
        run.require(web["policy"] in ("shared", "per-client"), "pool policy")
        run.require(
            0 < web["warm_opens"] <= load["warm"] and 0 <= web["timed_opens"] <= jobs, "open counts"
        )
        run.require(
            web["warm_opens"] + web["timed_opens"] == r["catalog"]["connections"],
            "origin and proxy socket counts",
        )
    times = [load[k + "_ns"] for k in ("p50", "p99", "p999", "max")]
    run.require(0 < min(times) and times == sorted(times) and load["elapsed_ns"] > 0, "latencies")
    run.require(0 <= r["steal"] <= r["ticks"], "ticks")
    for u in (r["web"], load["costs"], r["catalog"]):
        run.require(
            u["switches"] == u["voluntary"] + u["involuntary"] and u["user_us"] + u["sys_us"] > 0,
            "usage",
        )


if __name__ == "__main__":
    for engine in ("T", "U"):
        for pooled in (True, False):
            for width in (1, 4):
                print(
                    json.dumps(
                        trial(engine, pooled, list(range(width)), [4, 5], [6, 7], 800),
                        sort_keys=True,
                    ),
                    flush=True,
                )
