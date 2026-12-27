"""Matched HTTP/1.1 runs. Bind every endpoint to its own CPUs on Linux."""

import argparse
import contextlib
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import resource
import select
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
OHA_SHA = "2f866e7f941e7ea849e0b66ea93c94180d1449e3700c3939858659fe1c4d0614"
BIN = HERE / "target/release/unslow-http"
# Route, request or response body size, measured jobs, simultaneous connections.
CASES = {
    "echo": ("echo", 65536, 8192, 32),
    "large": ("echo", 1048576, 1024, 16),
    "upload": ("upload", 65536, 16384, 32),
    "download": ("download", 65536, 16384, 32),
    "quote": ("quote", 0, 32768, 32),
    "fork": ("fork", 0, 32768, 32),
}
ARMS = (("tokio", "tokio"), ("unslow", "tokio"), ("tokio", "unslow"), ("unslow", "unslow"))
# Each arm once per position and each directed neighbor once per four blocks.
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
PRIMARY = ("pool", "caller", "oha", "paced")
LONG = {"long-web": ["echo", "large", "upload", "quote", "fork"], "long-load": ["echo", "large"]}
PLACEMENT = ("web4", "load3", "external", "steady", *LONG, "sustained")
CLIENT_LAYOUT = ("load3", "long-load")
EXTERNAL = ("oha", "paced", "external", "steady", "sustained")
PANELS = PRIMARY + PLACEMENT


def require(ok, message):
    if not ok:
        raise ValueError(message)


def plan(panel, blocks, smoke=False):
    require(panel in PANELS and blocks > 0, "plan")
    external = panel in EXTERNAL
    for block in range(blocks):
        cases = list(CASES)
        if panel == "paced":
            cases = ["echo", "quote", "fork"]
        if panel in ("steady", "sustained"):
            cases = ["echo", "upload", "quote", "fork"]
        if panel in LONG:
            cases = LONG[panel]
        for c in cases[block % len(cases) :] + cases[: block % len(cases)]:
            route, size, jobs, lanes = CASES[c]
            if panel == "paced":
                jobs = 8192
            if panel == "steady":
                jobs = 16384
            if panel == "sustained":
                jobs = 49152
            if panel in LONG:
                jobs *= 3
            if smoke:
                jobs, lanes = 64, 4
            arms = ORDERS[block % 4]
            if external and panel not in PLACEMENT:
                arms = (0, 1) if (block + list(CASES).index(c)) % 2 == 0 else (1, 0)
            for position, i in enumerate(arms):
                server, client = ARMS[i]
                if panel == "caller":
                    server += "-ct"
                    client += "-ct"
                if panel in PLACEMENT:
                    engine = ("tokio", "unslow", "tokio-sharded", "unslow-sharded")[i]
                    server, client = (
                        ("tokio", engine) if panel in CLIENT_LAYOUT else (engine, "tokio")
                    )
                yield dict(
                    panel=panel,
                    case=c,
                    route=route,
                    size=size,
                    block=block,
                    position=position,
                    server=server,
                    client="oha" if external else client,
                    jobs=jobs,
                    lanes=lanes,
                    qps={"paced": 4000, "steady": 25000, "sustained": 25000}.get(panel, 0),
                )


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cpus(spec):
    # Fixed for every route, including cases with no price lookup.
    if spec["panel"] == "caller":
        return {"server": [0], "client": [4], "prices": [7]}
    if spec["panel"] == "client-1":
        return {"server": [0, 1, 2, 3], "client": [4], "prices": [7]}
    return {"server": [0, 1, 2, 3], "client": [4, 5, 6], "prices": [7]}


def ticks():
    values = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(values), values[7]


def bound(mask, command):
    return ["taskset", "-c", ",".join(map(str, mask)), *map(str, command)]


class Endpoint:
    def __init__(
        self,
        stack,
        program,
        mask,
        engine,
        role,
        route,
        size=0,
        port=0,
        lanes=0,
        jobs=0,
        *,
        workers=None,
    ):
        if workers is None:
            workers = len(mask)
        require(1 <= workers <= len(mask), "worker count outside CPU allowance")
        cmd = bound(mask, [program, engine, workers, role, route, size, port, lanes, jobs])
        self.process = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, bufsize=0
        )
        stack.callback(self.close)
        self.engine = engine

    def close(self):
        p = self.process
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()

    def read(self, word=None):
        p = self.process
        if word:
            p.stdin.write((word + "\n").encode())
        require(select.select([p.stdout], [], [], 45)[0], f"no reply from {p.args}")
        line = p.stdout.readline()
        require(line, (p.args, p.poll()))
        result = json.loads(line)
        if "owner" in result:
            require(result["owner"] == self.engine.startswith("unslow"), "runtime")
        return result

    def finish(self):
        result = self.read("quit")
        require(self.process.wait(timeout=10) == 0, self.process.args)
        require(self.process.stdout.read() == b"", "unexpected extra output")
        return result

    def begin(self):
        require(self.read("start") == {"started": True}, "startup")


def make_order(index):
    parts = []
    discount = subtotal = 0
    for i in range(8):
        key = (41 * index + i * 137) % 4096
        qty = 1 + (index + i * 3) % 11
        parts.append(dict(sku=f"SKU-{key:04d}", quantity=qty))
        cents = (100 + (key * 313 + 3) % 5000) * qty
        subtotal += cents
        discount += cents * ((3 if index % 3 == 0 else 0) + (5 if qty >= 6 else 0)) // 100
    tax = ((subtotal - discount) * 725 + 5000) // 10000
    req = dict(id=index, member=index % 3 == 0, items=parts)
    reply = dict(
        id=index, subtotal=subtotal, discount=discount, tax=tax, total=subtotal - discount + tax
    )
    return tuple(json.dumps(x, separators=(",", ":")).encode() for x in (req, reply))


@lru_cache(maxsize=128)
def expected(route, size, jobs, lanes, external):
    if route in ("quote", "fork"):
        if external:
            return tuple(jobs * len(b) for b in make_order(0))
        each, extra = divmod(jobs // lanes, 64)
        sizes = [0, 0]
        for i in range(64 * lanes):
            for j, data in enumerate(make_order(i)):
                sizes[j] += len(data) * (each + int(i % 64 < extra))
        return tuple(sizes)
    return jobs * (0 if route == "download" else size), jobs * (2 if route == "upload" else size)


def body_file(root, spec):
    route = spec["route"]
    path = root / spec["case"]
    if not path.exists() and route != "download":
        data = (
            make_order(0)[0]
            if route in ("quote", "fork")
            else bytes((i * 17 + (i >> 8) * 31 + 23) % 256 for i in range(spec["size"]))
        )
        path.write_bytes(data)
    return path


def oha_call(oha, body, spec, port, mask):
    args = [oha, "--no-tui", "-j", "-c", spec["lanes"], "-n", spec["jobs"]]
    if spec["qps"]:
        args.extend(["-q", spec["qps"], "--latency-correction"])
    if spec["route"] != "download":
        args.extend(["-m", "POST", "-D", body])
    args.append(f"http://127.0.0.1:{port}/{spec['route']}")
    env = {**os.environ, "TOKIO_WORKER_THREADS": str(len(mask))}
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    r = subprocess.run(bound(mask, args), capture_output=True, check=True, env=env, timeout=45)
    outer = time.perf_counter_ns() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    require(not r.stderr, r.stderr[:500])
    data = json.loads(r.stdout)
    require(
        data["statusCodeDistribution"] == {"200": spec["jobs"]} and not data["errorDistribution"],
        data,
    )
    summary = data["summary"]
    require(summary["successRate"] == 1, summary)
    lat = data["latencyPercentiles"]
    cpu = dict(
        user_us=round((after.ru_utime - before.ru_utime) * 1e6),
        sys_us=round((after.ru_stime - before.ru_stime) * 1e6),
        voluntary=after.ru_nvcsw - before.ru_nvcsw,
        involuntary=after.ru_nivcsw - before.ru_nivcsw,
    )
    cpu["switches"] = cpu["voluntary"] + cpu["involuntary"]
    return dict(
        costs=cpu,
        elapsed_ns=round(summary["total"] * 1e9),
        process_ns=outer,
        p50_ns=round(lat["p50"] * 1e9),
        p99_ns=round(lat["p99"] * 1e9),
        p999_ns=round(lat["p99.9"] * 1e9),
        max_ns=round(summary["slowest"] * 1e9),
        received=summary["totalData"],
        jobs=data["statusCodeDistribution"]["200"],
        status=200,
        errors=0,
        warm=0,
    )


def launch(program, oha, root, spec, *, masks=None, server_workers=None):
    if masks is None:
        masks = cpus(spec)
    external = spec["client"] == "oha"
    body = body_file(root, spec) if external else None
    with contextlib.ExitStack() as stack:
        price_port = 0
        db = None
        if spec["route"] in ("quote", "fork"):
            db = Endpoint(stack, program, masks["prices"], "tokio", "serve", "prices")
            price_port = db.read()["port"]
        server = Endpoint(
            stack,
            program,
            masks["server"],
            spec["server"],
            "serve",
            spec["route"],
            spec["size"],
            price_port,
            workers=server_workers,
        )
        port = server.read()["port"]
        if not external:
            c = Endpoint(
                stack,
                program,
                masks["client"],
                spec["client"],
                "call",
                spec["route"],
                spec["size"],
                port,
                spec["lanes"],
                spec["jobs"],
            )
            warm = c.read()["warm"]
        if db:
            db.begin()
        server.begin()
        t0, st0 = ticks()
        if external:
            client = oha_call(oha, body, spec, port, masks["client"])
        else:
            client = dict(c.read("start"), warm=warm)
        t1, st1 = ticks()
        server_result = server.read("stop")
        if db:
            price_result = db.read("stop")
        if not external:
            client.update(c.finish())
        server_result.update(server.finish())
        if db:
            price_result.update(db.finish())
        return dict(
            spec=spec,
            masks=masks,
            load=client,
            web=server_result,
            catalog=price_result if db else None,
            ticks=t1 - t0,
            steal=st1 - st0,
        )


def socket_counts(endpoint):
    # The initial data recorded totals only. Later executables also reduce
    # the completed connection tasks after the measured window closes.
    fields = {"min_calls", "max_calls", "at_most_one_call"}
    if not fields.intersection(endpoint):
        return
    require(fields <= endpoint.keys(), "incomplete connection counters")
    low, high, one = (endpoint[k] for k in ("min_calls", "max_calls", "at_most_one_call"))
    calls, n = endpoint["calls"], endpoint["connections"]
    require(
        all(type(x) is int for x in (low, high, one, calls, n)) and n > 0,
        "invalid connection counts",
    )
    require(0 <= low <= high <= calls and 0 <= one <= n, "invalid connection counters")
    require((low <= 1) == (one > 0) and (high <= 1) == (one == n), "inconsistent connection reuse")
    require(low * (n - 1) + high <= calls <= high * (n - 1) + low, "invalid requests per socket")
    if 0 < one < n:
        # One member of each group attains its reported extreme. All
        # other connections in the second group must serve at least two.
        require(
            low * one + high + 2 * (n - one - 1) <= calls <= low + one - 1 + high * (n - one),
            "socket counts",
        )


def validate(row, spec, *, masks=None):
    require(
        row["spec"] == spec and row["masks"] == (cpus(spec) if masks is None else masks),
        "plan or masks",
    )
    require(0 <= row["steal"] <= row["ticks"], "host usage")
    external = spec["client"] == "oha"
    client, web, db = row["load"], row["web"], row["catalog"]
    warm = 0 if external else 8 * spec["lanes"]
    jobs = spec["jobs"]
    sent, received = expected(spec["route"], spec["size"], jobs, spec["lanes"], external)
    require(client["jobs"] == jobs and client["warm"] == warm, "count")
    require(client["received"] == received, ("response bytes", client, received))
    if external:
        require(client["status"] == 200 and client["errors"] == 0, "oha result")
    else:
        require(
            client["ids"] == jobs * (jobs - 1) // 2 and client["sent"] == sent,
            "id or request bytes",
        )
    require(web["calls"] == jobs + warm and web["connections"] > 0, "server requests")
    require(web["connections"] == spec["lanes"], "expected one accepted socket per client lane")
    socket_counts(web)
    if not external and "min_calls" in web:
        require(
            web["min_calls"] == web["max_calls"] == jobs // spec["lanes"] + 8,
            "per-lane HTTP requests",
        )
    require((db is not None) == (spec["route"] in ("quote", "fork")), "catalog")
    if db:
        socket_counts(db)
        for name in ("connections", "calls"):
            require(db[name] == web[name], "price accounting")
        for name in ("min_calls", "max_calls", "at_most_one_call"):
            require(db.get(name) == web.get(name), "per-connection price accounting")
    times = [client["p50_ns"], client["p99_ns"]]
    if not external or "variant" in spec or spec["panel"] == "sustained" or "p999_ns" in client:
        times.append(client["p999_ns"])
    times.append(client["max_ns"])
    require(client["elapsed_ns"] > 0 and min(times) > 0 and times == sorted(times), "latencies")
    for costs in (web, client["costs"], db):
        if costs is not None:
            require(costs["switches"] == costs["involuntary"] + costs["voluntary"], "switches")
            require(
                min(costs[k] for k in ("user_us", "sys_us", "voluntary", "involuntary")) >= 0,
                "costs",
            )


def collect(path, program, oha, panel, blocks, smoke):
    require(set(range(8)) <= os.sched_getaffinity(0), "needs Linux CPUs 0 to 7")
    identity = {"application": sha(program)}
    if panel in EXTERNAL:
        identity["oha"] = sha(oha)
        require(identity["oha"] == OHA_SHA, "use the specified oha binary")
    with path.open("x") as out, tempfile.TemporaryDirectory() as root:
        for s in plan(panel, blocks, smoke):
            if s["position"] == 0:
                print(
                    time.strftime("%H:%M:%S", time.gmtime()),
                    panel,
                    s["block"],
                    s["case"],
                    flush=True,
                )
            r = launch(program, oha, Path(root), s)
            validate(r, s)
            out.write(json.dumps(dict(r, smoke=smoke, binaries=identity), sort_keys=True) + "\n")
            out.flush()
    require(identity["application"] == sha(program), "binary changed during collection")
    if "oha" in identity:
        require(identity["oha"] == sha(oha), "oha changed during collection")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("panel", choices=PANELS)
    p.add_argument("out", type=Path)
    p.add_argument("--blocks", type=int, default=8)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--binary", type=Path, default=BIN)
    p.add_argument("--oha", type=Path, default=HERE / "target/oha")
    a = p.parse_args()
    collect(a.out, a.binary.resolve(), a.oha.resolve(), a.panel, a.blocks, a.smoke)
