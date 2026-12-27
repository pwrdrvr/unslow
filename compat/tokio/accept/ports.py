"""Isolate bind and connect time from scheduler progress on a disposable Linux guest."""
import csv
import itertools
import json
from pathlib import Path
import subprocess
import sys

from run import pilot_source, ARMS, build, require

TREATMENTS = ("shared", "new_ip", "fixed_port")


def diagnostic():
    body = pilot_source()
    body = body.replace("mod usage;", """mod usage;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
static ADDR: OnceLock<SocketAddr> = OnceLock::new();
static BIND: AtomicU64 = AtomicU64::new(0);
static CONNECT: AtomicU64 = AtomicU64::new(0);""")
    body = body.replace('let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();',
                        '''let begin = Instant::now();
    let listener = TcpListener::bind(*ADDR.get().unwrap()).await.unwrap();
    BIND.fetch_add(begin.elapsed().as_nanos() as u64, Relaxed);''')
    body = body.replace('let client = Blocking::connect(addr).unwrap();',
                        '''let begin = Instant::now();
            let client = Blocking::connect(addr).unwrap();
            CONNECT.fetch_add(begin.elapsed().as_nanos() as u64, Relaxed);''')
    body = body.replace('    let mut durations', '''    BIND.store(0, Relaxed);
    CONNECT.store(0, Relaxed);
    let mut durations''')
    body = body.replace('    let name = &args[1];', '''    ADDR.set(args[4].parse().unwrap()).unwrap();
    let name = &args[1];''')
    body = body.replace('ten_yields,max_yields"', 'ten_yields,max_yields,bind_ns,connect_ns"')
    body = body.replace('{}",\n        results.wall,', '{},{},{}",\n        results.wall,')
    body = body.replace('.max().unwrap()\n', '''.max().unwrap(),
        BIND.load(Relaxed), CONNECT.load(Relaxed)
''')
    require(body.count("CONNECT.fetch_add") == 3 and body.count("BIND.fetch_add") == 1, "source")
    return body


def sockets():
    for line in Path("/proc/net/sockstat").read_text().splitlines():
        parts = line.split()
        if parts[0] == "TCP:":
            return int(parts[1+parts.index("tw")])
    raise ValueError("no TCP totals")


def address(treatment, seq):
    if treatment == "shared":
        return "127.0.0.1:0"
    net = 86 if treatment == "fixed_port" else 87
    port = 22827 if treatment == "fixed_port" else 0
    return f"127.{net}.{seq//250}.{seq%250+1}:{port}"


def plan(blocks):
    order = list(itertools.permutations(TREATMENTS))
    for block in range(blocks):
        for i, mode in enumerate(order[block % len(order)]):
            arms = ARMS if (block + i) % 2 == 0 else ARMS[::-1]
            for arm in arms:
                yield block, mode, arm


def main(runtime, out, blocks=24, count=256):
    path = out.with_suffix(".rs")
    path.write_text(diagnostic())
    build(runtime, out, path)
    print("local port range", Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().strip())
    print("initial time wait", sockets())
    with (out / "ports.jsonl").open("x") as f:
        for seq, (block, treatment, arm) in enumerate(plan(blocks)):
            dest = address(treatment, seq)
            before = sockets()
            call = [out / arm / "accept", "notify", str(count), "3", dest]
            result = subprocess.run(call, capture_output=True, text=True, timeout=24, check=False)
            after = sockets()
            row = dict(rep=block, route=treatment, arm=arm, before=before, after=after,
                       seq=seq, status=result.returncode)
            if result.returncode == 0:
                values, = csv.DictReader(result.stdout.splitlines())
                require(values.pop("mode") == "notify", "case")
                row.update({k: int(v) for k, v in values.items()})
                require(row["held"] == 3 and row["count"] == count, "arguments")
            else:
                print(result.stderr[-600:], flush=True)
            print(json.dumps(row, sort_keys=True), file=f, flush=True)
            if (seq + 1) % 24 == 0:
                print(seq + 1, after, flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *map(int, sys.argv[3:]))
