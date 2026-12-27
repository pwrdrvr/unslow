"""Exercise the unchanged scheduler and Criterion clients in an isolated Linux guest.

This is a functional check. It never reports speedups from these short runs.
Only use trusted local source and binaries. Some programs send signals, write
files and open TCP connections. Start in a clean, disposable directory.
"""
from collections import Counter
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile

from audit import ARMS, call, sha
from link import inventory
from stage import sources


def check(cond, msg):
    if not cond:
        raise ValueError(msg)


def read_links(tree, root):
    required = set()
    binaries = {}
    for arm in ARMS:
        for kind, name in inventory(tree, arm, "scheduler")[2]:
            required.add((arm, kind, name))
    with (root / "links.jsonl").open() as stream:
        for row in map(json.loads, stream):
            if row["group"] != "scheduler":
                continue
            key = row["arm"], row["kind"], row["target"]
            check(key in required and key not in binaries, f"unknown or duplicate target {key}")
            src = tree / "source" / row["source"]
            check(sha(src) == row["source_sha256"], f"changed source {key}")
            binary = root / key[0] / "scheduler" / key[1] / key[2]
            check(row["status"] == "linked" and sha(binary) == row["binary_sha256"],
                  f"need clean link for {key}")
            binaries[key] = binary
    check(required == binaries.keys(), "incomplete executable set")
    return binaries


def example_jobs(matrix, service):
    for mode in matrix.ROUNDS | matrix.FOCUSED:
        yield "probe", (mode, 4, 16)
    for mode, rate, lanes in service.CASES:
        yield "service", (mode, 4, lanes, service.per_lane(rate, lanes, True), rate)
    for case in "tiny stalled overflow consecutive alternating saturated recovery burst".split():
        yield "backlog", (case, 4, 4)
    for case in "single-start single-first pool-start pool-first".split():
        yield "construction", (case, 1 if case.startswith("single") else 4, 8)
    for case in "forest wide one read".split():
        yield "counts", (case, 4, 24)
    yield "deadlines", (4, 16)
    yield "external", (4, 20, 250, 32, 100, 50)
    for case in "current shared current-spawn shared-spawn mailbox deadline stream timed-stream".split():
        yield "handles", (case, 4, 24)
    for case in "handles set race yield".split():
        yield "joins", (case, 4, 4, 32, 24)
    for case in "framed timeout".split():
        yield "records", (4, 4, 128, case)
    for case in "inside outside".split():
        yield "ticks", (case, 4, 100, 1)
    yield "wait", (261227,)


def receive(stream, size):
    buf = bytearray()
    while len(buf) < size:
        packet = stream.recv(size - len(buf))
        check(packet, "unexpected EOF")
        buf.extend(packet)
    return bytes(buf)


def records(binary, args):
    """A fixed, non-paced TCP client with an independent per-batch oracle."""
    workers, lanes, size, mode = args
    bursts = 4
    with contextlib.ExitStack() as stack:
        proc = subprocess.Popen([binary, *map(str, args)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        stack.enter_context(proc)
        stack.callback(proc.kill)
        check(select.select([proc.stdout], [], [], 8)[0], "no address")
        port = int(proc.stdout.readline())
        sockets = []
        for i in range(lanes):
            sock = stack.enter_context(socket.create_connection(("127.0.0.1", port), 5))
            sock.sendall(bytes([i]))
            sockets.append(sock)
        check(select.select([proc.stdout], [], [], 8)[0] and proc.stdout.readline() == b"ready\n",
              "server startup")
        for seq in range(1, bursts + 1):
            sums = []
            for i, sock in enumerate(sockets):
                values = [(j or (seq << 32), ((i + 1) << 16) + j) for j in range(size)]
                sock.sendall(b"".join(struct.pack(">IQQ", 16, a, b) for a, b in values))
                sums.append(sum(a + b for a, b in values))
            for i, sock in enumerate(sockets):
                check(struct.unpack(">QQ", receive(sock, 16)) == (seq, sums[i]), "bad batch")
        for sock in sockets:
            sock.shutdown(socket.SHUT_WR)
        for sock in sockets:
            check(not sock.recv(1), "unexpected reply")
        out, err = proc.communicate(timeout=10)
        check(proc.returncode == 0 and not err, "server error")
        result = json.loads(out)
        check(result["records"] == [size * bursts] * lanes and result["case"] == mode
              and result["workers"] == workers, "partial delivery")
        return out.decode()


def validate(mode, args, output, matrix, service):
    check(output.strip(), "empty output")
    if mode == "wait":
        lines = output.splitlines()
        check(len(lines) == 160 * 6 * 25, "missing rows")
        cells = Counter()
        for start in range(0, len(lines), 25):
            wave = [s.split(",") for s in lines[start:start + 25]]
            shape = {(int(w[0]), int(w[1])) for w in wave}
            index, cell = shape.pop()
            check(not shape and index == start // 25 and wave[-1][2] == "io", "wave")
            check({int(r[3]) for r in wave[:-1]} == set(range(24)), "wrong task IDs")
            cells[cell] += 1
        check(cells == {i: 160 for i in range(6)}, "placement cells")
        return len(lines)
    if mode == "deadlines":
        labels = [line.split()[0] for line in output.splitlines()]
        check(labels == ["single", "double", "delayed", "phase", "io", "timer"], "labels")
        return len(labels)
    if mode == "ticks":
        records_out = output.splitlines()
        slots = [int(s.split(",")[0]) for s in records_out[1:]]
        check(len(slots) > 0 and sorted(set(slots)) == slots and
              0 <= slots[0] <= slots[-1] < args[2] * args[3], "tick IDs")
        return len(slots)
    data = json.loads(output)
    if mode == "probe":
        counts = data["ops"], data["samples"], data["secondary"]
        check(counts == matrix.expected(args[0], args[2]), "work count")
        check(len(data["workers"]) == args[1], "metrics")
    elif mode == "service":
        case, workers, lanes, per_lane, rate = args
        service.costs(dict(data, lanes=lanes, rate=rate, smoke=True))
        return data["count"]
    elif mode == "records":
        return sum(data["records"])
    elif mode == "backlog":
        check(data["ops"] == data["samples"] and data["rounds"] == args[2], "batch")
    elif mode == "construction":
        check(data["ops"] == args[2], "runtime count")
    elif mode == "handles":
        check(data["ops"] == 64 * args[2], "message count")
    elif mode == "joins":
        check(data["ops"] == args[3] * args[4], "join count")
    elif mode == "external":
        check(data["ops"] == args[1] * args[3], "external queue")
    check(data["ops"] > 0, "no work")
    return data["ops"]


def exercise(binaries, arm, kind, target, args, cwd, matrix, service):
    binary = binaries[arm, kind, target]
    row = dict(arm=arm, kind=kind, target=target, args=args)
    output = ""
    try:
        mode = target.removeprefix("scheduler_")
        if kind == "example" and mode == "records":
            output = records(binary, args)
        else:
            cmd = [binary, *map(str, args)]
            if kind == "example" and mode == "service":
                cmd.insert(0, binaries["stock", kind, target])
            status, output, seconds = call(cmd, cwd, 45)
            row.update(exit=status, seconds=seconds)
            check(status == 0, f"exit {status!r}")
        if kind == "bench":
            tests = re.findall(r"^Testing (.+)$", output, re.M)
            successes = len(re.findall("^Success$", output, re.M))
            check(tests and len(tests) == successes, "incomplete Criterion test output")
            check(len(set(tests)) == successes, "duplicate benchmark")
            if target == "rt_multi_threaded":
                check(set(tests) == set(matrix.CRITERION), "scheduler cases")
            row.update(benchmarks=tests)
        else:
            row.update(checked=validate(mode, args, output, matrix, service))
        row.update(status="passed")
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        row.update(status="failed", error=str(error)[:320], end=output[-480:])
    row["output_sha256"] = hashlib.sha256(output.encode()).hexdigest()
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tree", type=Path)
    p.add_argument("links", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    if sys.platform != "linux":
        p.error("use an isolated Linux guest")
    tree, root = args.tree.resolve(), args.links.resolve()
    list(sources(tree / "source"))
    for key in os.environ:
        if key.startswith("PROBE_"):
            p.error(f"remove probe override {key}")
    sys.path.insert(0, str(tree / "source" / "benches" / "scheduler"))
    import matrix
    import service
    binaries = read_links(tree, root)
    jobs = [("bench", name, ("--test",)) for arm, kind, name in binaries
            if kind == "bench" and arm == "stock"]
    jobs += [("example", "scheduler_" + case, params)
             for case, params in example_jobs(matrix, service)]
    check({(a, k, t) for k, t, _ in jobs for a in ARMS} == binaries.keys(), "missing coverage")
    counts = Counter()
    with args.out.open("x") as f, tempfile.TemporaryDirectory() as tmp:
        for kind, target, params in jobs:
            for arm in ARMS:
                row = exercise(binaries, arm, kind, target, params, tmp, matrix, service)
                print(json.dumps(row, sort_keys=True), file=f, flush=True)
                counts[arm, kind, row["status"]] += 1
                if row["status"] != "passed":
                    print(arm, target, params, row["error"], row["end"][-130:], flush=True)
    print(counts)
    return int(any(k[2] != "passed" for k in counts))


if __name__ == "__main__":
    sys.exit(main())
